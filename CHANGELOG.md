# Changelog

Release history for {brand}. Notable changes, newest first. Dates are release dates.

Sections follow [Keep a Changelog](https://keepachangelog.com): **Added**, **Changed**,
**Deprecated**, **Removed**, **Fixed**, **Security**. Anything that requires action on upgrade
is called out under **Upgrading**, and anything we know is still wrong is under **Known
limitations** — a changelog that only lists good news is not worth reading.

---

## [Unreleased] — What a merged draft changed, commit by commit

After a draft was merged, opening any of its commits under "merged N commits" said "No changes in
this commit", whatever its counts said. An imported entity's History was empty, and opening an
entity on a draft that hadn't changed it answered 404.

### Fixed

- **A merged draft's commits show what each changed.** Each change is read against the value it
  replaced, which every version row records. It used to be read against Published where the
  draft branched off, and a merge moves that point to the merge itself, where every change is
  already in: each change read as no change. Drafts merged before this release show their
  changes too, with no migration.
- **An open draft's earlier commits after a pull** read against what they replaced too, not
  Published after the pull, which showed changes the draft never made.
- **A pull shows what it brought in from Published**, as those revisions do. It used to show
  nothing: its own rows are only the draft's rewritten edits.
- **A commit of links alone lists them** ("Sales DB → orders"), as a large import's later
  commits are: a containment link whose child the commit didn't change is a row of its own,
  counted as a relationship. One whose child changed too stays under that child, as before. The
  same holds in the Changes tab and a Published revision's tree.
- **History, the summary and an entity's revisions open by the name the canvas uses**, its urn
  or `gv:<id>`. An imported entity's id is not its urn, so its History said "No history for this
  entity yet" and hid "See history". A deleted entity's History opens by its urn too.
- **Opening an entity on a draft that hadn't changed it** reads it as unchanged instead of
  answering 404 "not in this change list".

### Known limitations

- A commit's tree places each change where the entity sits now, on the draft or Published:
  a table created in one commit and filed under a schema in a later one shows under that schema
  in both.
- A draft's commit on a fork reads a value only the fork's parent holds from where the draft
  branched off, as before.
- A closed draft's commits are removed after `drafts.keepClosedDays` (30 by default). Opening
  one then answers 410 `draft_pruned`, as before.

## [Unreleased] — The app works behind a transaction pooler

Behind a transaction-mode pooler (PgBouncer, or Cloud SQL's managed pooling, with
`DB_POOLER_MODE=transaction`), some of the app's connections were refused, and some left a lock or
a setting on a pooled server connection for other clients to find. Each case was reproduced
through PgBouncer 1.22 in transaction mode before its fix.

### Fixed

- **Reads of a versioned graph connect.** The route engine, which every such read goes through,
  set its 2 s statement limit at connect, and PgBouncer refuses that (`unsupported startup
  parameter: statement_timeout`). Behind a pooler it now sets the limit inside each transaction.
- **The read-only pools connect, and with them the readiness probe.** They set
  `default_transaction_read_only` at connect, which PgBouncer refuses too, so a pod behind a
  default PgBouncer never became ready. Behind a pooler each of their transactions now begins
  read only.
- **Job lease renewals from several workers don't collide.** The lease keeper kept asyncpg's
  prepared statements. With three workers renewing at once, two failed with `prepared statement
  "__asyncpg_stmt_…" already exists`, one of them on every renewal.
- **The change-list build lock is released.** It was a session's lock, taken and released in
  different transactions, so the release could go to another server connection: 6 of 20 locks
  stayed held, and the next build of that change list waited up to 90 s. It is now held in a
  transaction kept open until the build ends.
- **The heads-identity upkeep leaves no setting behind.** It set a session lock timeout of 5 s,
  which stayed on the server connection: 2,067 of 2,432 other sessions ran with it during the
  upkeep. Behind a pooler, each statement that needs the limit sets it for its own transaction.

CI's versioning end-to-end job runs these cases through a PgBouncer in transaction mode.

### Upgrading

- **Run migrations on a direct connection,** not through the pooler. The upgrade job holds a
  session-level advisory lock for the whole upgrade, and one migration sets a session lock
  timeout. The Helm upgrade job reads the app's `MANAGEMENT_DB_URL`, so point it at the
  instance's direct address ([scaling guide](docs/SCALING_CONCURRENT_USERS.md) §4.8).

### Known limitations

- **A graph request holds up to three of the pooler's server connections at once.** It holds its
  data-source read's transaction for the whole request, and takes connections from other pools
  while it does. Behind PgBouncer with a pool of 20, 40 concurrent canvas reads took 32 s at the
  median, and some failed with 503; on direct connections the same reads took 0.4 s. Size the
  pooler's pool for three server connections per concurrent graph request (scaling guide §4.5).
- **Tested against PgBouncer only,** not against Cloud SQL Managed Connection Pooling.

## [Unreleased] — An import window's reads stay fast in a partition many graphs share

An import's read of each window's current heads took 5 to 10 s, where it takes well under a
second. It ran in a database partition that many graphs share, as all 64 are in production.
Postgres had kept one plan for the read, made for no graph in particular: it walked the draft's
every head and tested each against the window's 10,000 ids one by one. In a database whose every
partition holds 300 small graphs, a round trip of 100,000 nodes and 100,000 relationships took
9,057 s for three cycles before this change, and 391.8 s after.

### Fixed

- **The versioned store plans each run of a statement for its values.** From a prepared
  statement's sixth run, Postgres could keep one plan made for no graph in particular. Each
  connection now sets `plan_cache_mode = force_custom_plan` (`GRAPHVER_PLAN_CACHE_MODE`; `auto`
  leaves it to Postgres): the pool's, and the connection of its own that an export of a draft
  reads all of it through. A plan made for its values hashes a window's ids and reads only the
  graph's partition. Behind a transaction or statement pooler (`DB_POOLER_MODE`), statements are
  not kept at all, so each run is planned for its values there too. The same plans slowed reads
  well beyond imports: in the crowded database below, building the change list of a draft of
  200,000 changes stopped at the 300 s limit and now takes 3.7 s, and loading a 100k + 100k
  graph into FalkorDB took 577 s and now takes 29 s.
- **An import keeps the planner's statistics up with the draft it grows.** Postgres plans a read
  of a branch for the rows its statistics give it, and those lag a branch an import is growing:
  - **A draft they don't know at all** (one opened after its partition was last analyzed, where
    the statistics list every branch the partition holds) is a row at most to them. Every index of
    the heads then costs the same for one key, and an edge window's lookup of its rows' ends, a
    probe a pair, walked the whole draft for each pair. In a new database of 60,000 nodes and
    60,000 relationships, an import changing every relationship took 15.1 s for its second window,
    against 2.7 to 3.2 s for the others; it now takes 2.7 s, and the import 24.2 s against 35.6 s.
  - **A branch they saw at a fraction of its size** is read whole by a window's read of a set of
    keys, where finding the keys costs less. In the crowded database below, a 500,000 + 500,000
    import's last tenth of windows took twice as long as its first; they now take at most 28 %
    longer.

  The import now refreshes the statistics of the graph's heads after its first window of nodes
  or relationships that writes rows, then each time its windows have written as many rows again
  and a window's worth: six times for 500,000 rows of a kind. It refreshes that kind's versions,
  a wider table, on the same schedule only while the planner gives the graph fewer rows there
  than half of what the windows wrote: a new graph, or one the import more than doubles. A round
  trip's imports leave them as they are.
- **An entity's version as of an earlier commit is read from that entity's history**, never by
  walking the branch's versions for each entity, whatever the statistics say about the branch.

### Measured

On 4 CPUs with Postgres 16 ([09](docs/versioning/09-scale-limits-and-roadmap.md) §2, "An import
into a partition many graphs share"), before → after:

- **In a database whose 64 partitions each hold 300 small graphs:**
  - **First import of 100,000 nodes and 100,000 relationships into a new graph:** 902.6 → 58.1 s.
  - **A round trip of that graph** (three cycles of export, change every row, import and publish):
    9,057 → 391.8 s, each import 1,800–1,951 → 72.9–76.5 s.
  - **First import of 500,000 nodes and 500,000 relationships:** 318 s. It wasn't run before this
    change: the 100k import's relationship windows grew eightfold, the last to 139 s.
- **In a new database, where the graph has its partition to itself:** a round trip took 375.2 s
  before and 391.5 s after. The refreshes take 2.6 s of each import.

### Upgrading

- **No migration.** `GRAPHVER_PLAN_CACHE_MODE` defaults to `force_custom_plan`. Set it to `auto`
  to go back to Postgres' own choice without a code change; it is read when a process starts.

### Known limitations

- **`GRAPHVER_PLAN_CACHE_MODE=auto` brings the slow reads back** in a partition many graphs share.
- **Each import pays for its refreshes:** about 2.6 s of a 100k + 100k import, even where the
  statistics already know the graph, since a draft's heads are new to them.
- **The import's refreshes need the tables' owner**, as its one ANALYZE before already did. Without
  it they are skipped, with a warning in the log.
- **Bulk writes other than an import leave the statistics to autovacuum**: a publish, or a large
  write through the API.
- **The routing and job-lease connections still keep prepared statements behind a transaction
  pooler** (`DB_POOLER_MODE=transaction`, which the production Kubernetes overlay sets). This
  predates this change, and it can fail a statement with `prepared statement ... already exists`.
  The lock connections no longer do.

---

## [Unreleased] — A large draft on the Context View: what each row holds

On a draft of 500,000 changes the Context View's columns looked almost as they did on Published:
most changes sat inside rows nobody had opened, and nothing said which rows to open. Review &
Save also offered nothing to publish until the draft's changes had been counted by type.

### Added

- **A folded row says how many saved changes it holds, at any depth.** On a draft, each
  container the canvas has loaded shows a count ("6.2K") over a thin bar split new, edited and
  removed. Its tip gives the split in full. Children not loaded yet count too. A click steps
  through those changes on the canvas, one at a time, each opened in its column; on a draft too
  large to list (past `GRAPHVER_CHANGE_LIST_MAX`) it opens the row instead, where each child's
  count leads further down. An opened row shows no count: its children do.
- **A switch for it, per person:** Count changes inside rows, in the Context View's Display menu
  and on Preferences (Drafts). On by default. Reset leaves it alone, as with the relationship-ends
  switches. Nothing is asked while it is off, or while the draft's saved changes are hidden.
- **`POST …/diff/inside`** answers how many of a draft's changes sit beneath each container named
  (up to 2,000), by the rule the Changes tree counts by. **`…/diff/entries?under=`** lists them, in
  the tree's order. See `docs/versioning/06-api-reference.md`.
- **Step through, on the large-draft overview.** On the Context View, the overview above the
  canvas steps through the draft's saved changes, as the bar's counts do.

### Changed

- **Hiding the large-draft overview is remembered for that draft** on this browser (the last 50
  drafts), and a button on the bar shows it again. It used to come back each time the canvas
  opened.
- **Review & Save offers to publish a large draft while it is being counted.** With nothing new
  staged, the panel says how many changes the draft holds ("515,800 changes"), lists them, and
  offers Publish this draft…. It used to say "Nothing pending" until the count by type arrived,
  up to a minute at 500,000 changes, or for good if that count failed. The Review & Save button
  and the change navigator's Saved count read the same total.

### Fixed

- **A copied-link confirmation in the trace panels no longer outlives the panel.** Copying a
  link from the trace history or the Share popover, then closing it within 1.8 seconds, left a
  timer that later updated a panel no longer on screen.

### Performance

Measured on a local Postgres, 2,000 containers asked:

| Draft | First answer | Again |
| --- | --- | --- |
| 218,800 changes (listed: the Changes tree's own counts) | 13.0 s | 0.03 s |
| 515,800 changes (counted a page at a time) | 18.9–30.3 s | 0.03 s |

A page of the changes beneath a container takes 0.01 s. Counts are made once per draft head and
kept by each server process. A reader asks again while they are made (503 `change_list_busy`),
within the change list's three-minute budget, and keeps the last counts until new ones arrive.

### Known limitations

- **Past `GRAPHVER_CHANGE_LIST_MAX`, a count can't be stepped through.** The changes beneath a
  row aren't listed there, so the count opens the row instead.
- **Each server process makes its own counts for a draft past that cap.** The draft's change list
  is shared between processes; these counts aren't yet.

## [Unreleased] — Large drafts open, list and publish at any size

A draft of 70,000 to 500,000 changes could show "Still preparing these changes" for ever in
Changes and Reviews, log a 409 on opening, offer nothing to publish, and keep reloading the canvas
without drawing it.

### Added

- **An overview of a large draft, above the canvas.** Past `GRAPHVER_DIFF_TREE_MAX_CHANGES`
  (20,000 changes) the canvas draws what is in view, and a band under the versioning bar says what
  the draft changes. It shows the total at once, then new, edited and removed, entities and
  relationships, and the four largest types. Each count opens the Changes list narrowed to it.
  The band can be hidden until the draft is opened again.

### Changed

- **Publishing a large draft doesn't wait for its counts.** The bar, the Publish dialog and Review
  & Save take the draft's total from the slim diff, so Publish and Submit for review are offered
  while the breakdown by type is counted. Past the request's limit, publishing (with or without
  review) runs as a job, as before: a draft of 515,800 changes published without review in 77 s.
  "Preparing publish…" no longer covers the screen.
- **Opening a large draft no longer logs a 409.** `GET …/diff-vs-main?payloads=changes` past the
  tree's cap answers `{added: [], removed: [], modified: [], tooLarge: {changed, limit}}`. With
  `payloads=all` it still answers 409 `too_large_for_tree`.
- **Every wait on a change list is bounded.** The Changes tab's tree summary, a review's summary
  and its decisions answered only once the draft's change list was built, however long that took.
  They now answer within `GRAPHVER_CHANGE_LIST_ANSWER_SECS` (20 s) as the change list does, and
  the browser asks again for up to three minutes, then says so, with Try again.
- **A large draft's top level and type lists are ordered once.** Each page used to read the whole
  draft: about 2.3 s a page at 516,000 changes. Its first 20,000 rows are now kept per draft head
  and shared by every page: 7 pages of the top level take 2.8 s instead of 16.2 s, and a type's
  later pages 0.01 s instead of 1.5 s.
- **The freshness poll counts a draft's changes no further than it needs** (10,001).

### Fixed

- **"Still preparing these changes" no longer repeats for ever.** A change list is built under a
  limit of `GRAPHVER_CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS` (2 minutes) a statement, not the
  15 s readers have. A build that still runs past it is logged, with the statement and how long it
  took, and answered `503 change_list_failed`: the screen says the changes couldn't be prepared,
  with Try again. A statement past 15 s used to be cancelled, answered "still preparing", logged
  nowhere and started again on every ask.
- **The canvas no longer reloads while it learns what a large draft did.** Past
  `GRAPHVER_CHANGE_LIST_MAX`, the canvas asks what the draft did to the nodes it has loaded,
  2,000 at a time. Each answer that found new entities reloaded the whole canvas, which loaded more
  nodes to ask about. It now loads once, and marks the answers as they come.

### Upgrading

- One setting, read at start: `GRAPHVER_CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS` (default
  120,000). Nothing else to do.

### Known limitations

- **"+N new" isn't shown for a draft past `GRAPHVER_CHANGE_LIST_MAX`.** Only what the draft did
  to loaded nodes is known there, so it can't say how many new entities aren't drawn. The overview
  counts every new one.

## [Unreleased] — A draft of a million changes opens on the canvas

A draft that an import of half a million rows left unpublished never opened. Every web process
first built all of the draft's changes in memory, about 2 KB a change, and the canvas's first
reads waited on that: half a minute and 3 GB at a million changes.

### Changed

- **A large draft is read from Postgres a page at a time.** Past `GRAPHVER_DRAFT_OVERLAY_MAX`
  (200,000 changes, counting what was published since the draft was made), the canvas no longer
  draws a draft over the published graph. It reads the draft from Postgres: each read finds its
  page through the draft's head pointers and loads only what it shows. At 500,000 and 1,000,000
  changes the first view takes about 3 s instead of 31 to 66 s, an expand of a container of
  167,000 children 1.8 s, and a web process about 140 MB instead of 1.7 to 3.3 GB (doc 09,
  "Opening a draft of a million changes").
- **Its search runs on the published graph, and says so,** as an overlaid draft's does. Counts,
  rule membership and the property catalog are the published graph's own, so an import still
  running into the draft never makes them count again.
- **Containment walks, traces and expands read only the edges they follow.** Each step used to
  read every edge of a node, of any type and in either direction; it now reads those of the types
  and the side it follows.

### Upgrading

- Two settings, both read at start: `GRAPHVER_DRAFT_OVERLAY_MAX` (default 200,000), the changes
  past which a draft is read from Postgres, and `GRAPHVER_DRAFT_PG_MAIN_MAX` (default 1,000,000),
  the entities the published graph may hold for that. Nothing else to do: no migration, and drafts
  under the cutoff read as before.

### Known limitations

- **A draft of a published graph of more than 1,000,000 entities is still overlaid,** at any size.
  Read from Postgres, a draft's top level, a type's list and simple search go through the published
  graph's nodes too, which takes longer the larger it is: 12 s with a cold cache at 1,000,000,
  against the 15 s a statement may take. Reading the published graph's part of those three from
  FalkorDB, as the overlay does, would lift the limit.
- **A first view can still take 8 to 12 s:** 7.8 s for a draft whose one top-level container holds
  167,000 children (its lineage roll-up), and 12 s (5 s cached) for a draft that rewrote every node
  of a published graph of 1,000,000 entities. Simple search on such a draft takes 6.7 s.

## [Unreleased] — Imports you can follow from anywhere

An import runs on the server for minutes, but nothing outside its dialog showed it: the dialog
couldn't close while it ran, and whoever left the page, reloaded or looked from another tab never
saw it again. No one else saw it at all, even while it wrote into a draft they were looking at.

### Added

- **The imports tray.** Every import queued or running in the workspace that you may see shows
  bottom right, on every page, above the exports: by graph, then by draft, with who started it and
  how far it has got. Clicking one opens the Import dialog on it. One you started stays once it
  ends, saying what it changed or why it failed, with Review changes, until dismissed; a toast says
  so too. It is read from the server every 5 s while an import runs (every minute while none
  does, and not while the tab is hidden), so it holds after a reload, in every tab and on another
  device.
- **On the canvas**, the versioning bar says when an import is writing into the graph it shows:
  "Importing into this draft… 42%", with how many more are running into the graph's other drafts,
  or, on Published, how many are running into the graph. When one into the draft the canvas is on
  ends, the canvas reads the draft again.
- **`GET /api/v1/{ws}/versioning/imports`** lists the imports queued or running in a workspace,
  narrowed to a graph (`graphId`) or a draft (`branchId`), with how far each has got and who
  started it. A graph's import history (`GET …/graphs/{gid}/imports`) takes `branchId` too, and its
  jobs say how far they have got.
- **Inbox notices for imports.** Whoever started an import is told when it completed a minute or
  more after it was asked for, or when it failed: what it changed and where, or why it stopped.

### Changed

- **The Import dialog may close once the file is up.** The import carries on on the server, and
  the dialog says so. While the file uploads it stays open, saying that closing it stops the
  upload, which runs in the browser.
- **The Import dialog, opened again, shows an import running into its draft** instead of the form:
  a draft takes one import at a time. On Published, where each import makes a draft of its own, it
  lists the imports running into the graph, each to follow, above the form.

### Fixed

- **A link to another draft of the view you are on no longer flips the canvas between the two.**
  The canvas's link and its draft each wrote back the other's old value, about once a second for
  good, and the canvas read both drafts at every turn. Review changes on an import into another
  draft of the view showed it, as did any link in the app to such a draft.

### Upgrading

- **One online migration**, `20261210_1000_gv_import_notices`: a partial index the notices sweep
  reads ended imports through, built `CONCURRENTLY`. See [MIGRATIONS.md](docs/MIGRATIONS.md#import-notices).

### Known limitations

- **The tray follows the workspace you are in.** An import running in another workspace shows once
  you switch to it; if it ends first, its Inbox notice tells you (for imports of a minute or more,
  and failures).
- **A short import started elsewhere** (another tab, the API) that ends before the tray next reads
  (every minute while no import runs) never shows in this tab. If it failed, its Inbox notice says
  so.
- **Cancelling an import** is still not offered: an import runs to its end once its file is up.

## [Unreleased] — A large draft's changes, listed

An import of half a million rows into a draft left a draft whose changes nobody could see. Its
Changes list showed counts and said it was too large to list. "Counting changes…" on the canvas
could spin for twenty minutes. Review changes, at the end of the import, left the canvas on
Published.

### Added

- **A draft's changes are listed at any size.** Past `GRAPHVER_CHANGE_LIST_MAX` (250,000 changes)
  a draft's Changes list used to show its counts alone. It now lists every change, a page at a
  time, in the order the changes are kept, under the same filters, and exports them as CSV. A
  page reads at most 50,000 of the draft's changes, so a search that few changes match shows what
  it has found so far as it goes on looking. The Hierarchy layout and discarding changes need the
  whole list, so neither is offered past the cap. Published's revisions past the cap are still
  counted, not listed.
- **The canvas marks a large draft's changes on the nodes it has loaded.** Past the cap, the
  draft's index for the canvas holds no entries, so the canvas marked nothing. It now asks what
  the draft did to the nodes it has loaded, 2,000 at a time, and asks again when the draft moves
  on (`POST …/diff/statuses`).

### Changed

- **An import into a draft builds the draft's change list before it reports done.** It used to
  report done first, so whoever opened the draft straight away waited for the list to be counted.
  The import's progress now says "Preparing the list of changes…" while it builds it: about 7 s at
  500,000 changes and 14 s at 1,000,000.
- **"Counting changes…" ends.** A reader waits at most `GRAPHVER_CHANGE_LIST_ANSWER_SECS` (20 s)
  for a change list being built; past that it is told the list is still being prepared, and the
  build goes on. The canvas asks again for up to three minutes from its first ask, then says it
  couldn't count the changes, with Try again. It used to wait up to 90 s for another process's
  build, past the browser's 45 s limit, and asked again 24 times: about twenty minutes. The bar's
  counts now come from the change list's summary, so the canvas's index of the draft, up to 17 MB,
  no longer holds them up.

### Fixed

- **Review changes, at the end of an import, opens the import's draft.** An import from Published
  writes into a new draft, but both Import dialogs ignored it and opened the Changes panel on the
  canvas's own version. It now switches the canvas to the import's draft, with the view the import
  was started from, and opens its changes.

### Known limitations

- **The canvas is still slow to open a draft this large.** Every canvas read of a draft first
  builds the whole draft in each web process: at 1,000,000 changes its first read takes about 30 s,
  the canvas's first paint about 65 s, and each process holds about 3 GB.
- **Stepping through changes one at a time stops at the cap.** Past `GRAPHVER_CHANGE_LIST_MAX` the
  change navigator still says there are too many to step through: the list has no positions to
  step to. Narrow the list instead, or open each change from it.

## [Unreleased] — Round trips that cost what they change

Exporting a versioned graph, changing a property on every node and relationship, and importing it
back was slow, and slower every time. Each import window looked up the entities it named by reading
every version of them ever written, on every branch. Each round trip added two more versions of
every entity, and the landing in FalkorDB read every updated entity before writing it. Current
state is now read from each branch's heads, under their own indexes, and the landing reads only
what may have lost a property. On the harness's 4-CPU machine, at 100,000 nodes and 100,000
relationships, a full-update round trip now takes the same time every cycle:

| | Before (4th round trip) | Now (round trips 9 to 16) |
|---|---:|---:|
| Import | 216 s (159 s at the 2nd, growing each time) | 79–96 s |
| Publish | 28 s | 29–34 s |
| Landing in FalkorDB | 55 s | 28–36 s |

At 500,000 nodes and 500,000 relationships a round trip changes 1,000,000 entities. On a container
about a fifth slower than the one above, such a round trip imported in 432 s, published in 153 s
and landed in 197 s: each step 4.9 to 6.7 times what a 100k round trip took on that container, for
five times the changes.

### Added

- **Export only some entity types.** The Export dialog of a data source with version control lists
  its entity types under "Only these types". Pick some, and the export holds only entities of those
  types, with the relationships whose ends are both of them; the export tray names the types. An
  export of a selection, or of a data source without version control, doesn't offer it.
- **A relationship says where each of its ends sits.** Each end is named, with the containers above
  it, top first (`Platform › Sales DB › Public`): a long path keeps its top and the two nearest, and
  its tip holds the whole path. This shows wherever a relationship is looked at: the relationship
  drawer (its two ends, and each relationship a line rolls up), the tip on a hovered line, the
  Edge Explorer (which showed raw URNs), "Link to…", the type picker after drawing a link, and
  Review & Save. An entity not saved yet is placed by the canvas's own links up to the first saved
  container. Staged-change summaries name the ends instead of giving their URNs.
- **A relationship reads as its two ends wherever changes are reviewed.** In Review & Save (List
  and Hierarchy alike), the draft's saved changes, revision and branch comparisons, What changed
  and a review's page, a relationship's row reads "Orders → Sales", with its type and where both
  ends sit under it. Opened, it shows a From and To card — each end's name, type and containers,
  joined by the relationship and its direction — in place of rows of raw ids; a reversed one says
  which way it now runs, and a new or removed one, which showed nothing, shows its ends. The server
  sends both ends' containers as of the state compared, so a comparison of an older revision says
  where the ends sat then. Relationships a delete takes with it are named by their ends and type
  (they showed the last characters of each id), as are a comment thread on one, a conflict on one,
  and a Publish check that names one. Review & Save's sentence names the type as it reads —
  "Connected Orders → Sales as feeds", not "as FEEDS" — and the canvas and Reviews tours now
  point to both the ends and the switch for their containers. An import's preview names a
  relationship it wrote by its two ends and type, in place of the file's keys. So does the
  review that turning on version control can pause for: a connection in the source more than
  once, and a value on one, are named by their ends as the copy wrote them, the id on hover — or
  shown as the id, for an end it holds no item for.
- **Switches for where relationship ends sit.** Display → Relationships (on every canvas) and
  Preferences → Relationships turn the containers off, for you only: ends are then named without
  them, and the canvas doesn't look them up. A second switch, on the Context View and in
  Preferences, turns them off in the tip on a hovered line alone. Both are on by default.
- **Find a held connection by its ends' names.** The review that turning on version control can
  pause for finds a connection, or a value on one, by either end's name, in any case, as well as
  by its id, a property or a value: "Find by name, id or value…". It matched ids and raw values
  alone, so "Orders" found nothing in a list that reads "Orders → Revenue".
- **Each end's ID, for the Technical view.** With **Show entity IDs** on (the canvas's Display
  menu, and now Preferences → Entity IDs), an opened relationship's From and To card shows each
  end's ID under its name, with a copy button: in Review & Save, the draft's saved changes,
  comparisons, a review's page and the change tree, and on a held connection in the enable
  review. The Business view shows none, and names an end the copy holds no item for by the
  readable end of its id (`users`, not `urn:li:dataset:users`), the whole id on hover.
- **See what an import will do before it starts.** The Data step of a View package's import, and
  the Import dialog for a file of up to 8 MiB, say in one sentence what the import will do where it
  goes ("In UAT · Sales, this adds 12, updates 40 and removes 3. It leaves 512 as they are."), with
  a tile for each count, what it removes by name (a relationship by its ends), what goes with
  those, and the rows that won't apply and why. The Technical view adds each removal's ID with a
  copy button. A larger file says it is too large to preview: its draft's review is its preview.
  Changing a choice asks again, and reads as loading until the new answer comes. The dry run
  (`POST …/imports/validate`) now takes `reconcileMode`, `replaceScope` and `viewId` and counts
  what it would remove; `POST /views/transfer/packages/{uploadId}/data/preview` asks it of a
  package.
- **Carry dev's removals to UAT and prod.** A View's package now carries what its source deleted of
  what the View held when it was last exported as a package. On the Data step, **Also remove what
  was deleted in dev** (off by default; it names the package's environment) removes those in the
  target too, with what they contain and their relationships, and asks to confirm at 25 or more.
  It never removes what dev only took out of the View, what exists only in the target, or what the
  target changed since it was promoted: that one is listed under Needs fixing and kept. A whole
  data source's package still only adds and updates.
- **A View's package carries the containers above its entities.** The target creates any it is
  missing, and leaves one it already has as it is, with its own properties and place. They travel
  as rows with a new `_op`, `ensure`: create the entity if the target has none, otherwise change
  nothing. They are never pinned to the View as its roots.
- **A promotion records where it came from.** Its draft is named for what it brings ("Promote:
  Finance lineage v7 from dev"), and its description gives the environment, the View and version,
  the package file, who exported it and when, and the removals it carries. The data source's
  history shows, under each published revision, the draft it came from and that draft's
  description, opening a long one in full. The revision log gives both
  (`source_draft_name`, `source_draft_note`).
- **A promotion keeps what the target changed since the last one.** A View's package names each
  item's versions at the View's earlier packages (`priorVersions`). Where UAT changed an item
  after it was promoted, the next promotion merges from the version UAT took: dev's changes since
  apply, and UAT's own stay, field by field. A field both changed is listed under Needs fixing,
  naming it, and kept as UAT has it. The preview says so beforehand. Before, dev's values
  overwrote every field of an item both had changed.
- **An entity's history says which draft each published step came from.** A promoted entity's
  history shows, on the step that brought it, the draft ("Promote: Finance lineage v7 from dev")
  and what it says of where the data came from. The history API gives both on each published
  version (`source_draft_name`, `source_draft_note`).
- **A fix brought back to where its data came from keeps the edits made there.** NDJSON, JSON and
  Excel exports, as View packages already did, list the versions of each item that arrived with an
  import (`priorVersions`, from the 20 newest published imports). Excel keeps them in a hidden
  column; CSV and TSV leave them out. An import merges from the newest it holds, so bringing UAT's
  or prod's fixes back to dev, as a package or as a data file edited offline or not, keeps dev's own
  edits, field by field. Before, such a file's values overwrote every field of an item both had
  changed. Only an item changed since it arrived carries any, so an export grows by nothing where
  nothing was imported, and an import reads at most 50 of a row's versions.
- **Reviews and published revisions say which draft they came from.** A review's page names its
  draft ("From draft “Promote: Finance lineage v7 from dev”") with what the draft says of itself,
  where its title doesn't already say it; Review Center rows give that note on one line under the
  draft's name, and the review drawer's overview gives it in full. Each published revision in a
  View's History tab does the same. Every review read gives the note (`sourceBranchNote`), and the
  lists give the draft's name (`sourceBranchName`) as the single read did, both in one read a page.

### Changed

- **A relationship opened in a review says what each end is and where it sits.** The change open
  on a review page showed a relationship's ends without where they sit; it now asks for them, and
  that change list's ends card and a revision's tree give each end's entity type too. A revision's
  tree takes its ends' names from the server rather than from its label, so a relationship whose
  ends' names hold "→" keeps its From / To card. Change-list rows and tree leaves give each end's
  type (`sourceType`, `targetType`), and leaves each end's name (`sourceName`, `targetName`).
- **The import preview says when it can't merge.** It counts the items that share no earlier
  version with the file ("3 entities share no earlier version with this file"), whose values the
  file then replaces, so they can be checked in the draft first. A dry run gives the count beside
  its summary (`unshared`). A clash between two environments reads the same for any file: "changed
  both here and where this file was made, since the last version they shared: description —
  change it here, or there and export again".
- **Where an entity sits is looked up once.** Every drawer, tip, list and canvas asks for the
  containers above an entity through one shared lookup per data source, batched, instead of each
  asking again: hovering a line or reopening a drawer no longer sends a request each time. Saving
  a draft asks again. An end that is no longer in the graph shows its name without containers,
  rather than "…" for good.
- **A held connection reads by its ends throughout the enable review.** A screen reader names one
  by its ends ("Connection Orders to Revenue") rather than its id, and a value on a connection
  shows its ends and readable type as the connections above it do, in place of plain text.
- **A relationship keeps its id from one environment to the next.** Importing an export or a View
  package (dev → UAT → prod) kept each node's `urn:uuid:` id but gave each new relationship an id
  derived from its ends, so the same relationship had a different id in each environment. A new
  relationship now keeps a `urn:uuid:` id its row gives when nothing in the target holds it, as a
  node does. An id a deleted entity held is not reused. Matching is unchanged: the relationship of
  the row's ends and type still wins, so importing again makes nothing twice.
- **An "Add more data" import into a View that shows entities by type no longer pins what the View
  already shows.** Such an import used to pin every new top-level entity to a layer in the draft's
  copy of the View: one more entry in the layout that every open of the draft reads, and sends back
  whole with every layout edit. It now pins only what neither a layer's rule nor the entity's own
  `layerAssignment` places. A Replace import still pins everything it adds, because what a View has
  pinned is what its next Replace may delete and what its export takes. So a Replace from the View
  after an Add more doesn't remove what that Add more added, and is refused if the View has nothing
  pinned. A View that lists its own entities is pinned as before.

- **An import no longer slows down as the graph's history grows.**
  - `entity_heads` now carries what each entity is: a node's urn, qualified name and type, and a
    relationship's ends and type. Partial indexes cover those columns. An import finds nodes by urn
    or qualified name, and relationships by the (source, target) pairs its rows name, through those
    indexes. Bulk property jobs do the same.
  - A read of a branch at a point in time takes each entity from its head when the head is at or
    before that point. Otherwise it probes the log once for that entity. This covers drafts, main at
    a draft's base, as-of reads and Merkle reads. A lookup now costs what its window names, not what
    the graph's history holds.
  - A window hands what it read to its write. It no longer reads every entity again to apply its
    operations, unless the draft moved in between.
  - A relationship row whose ends name live nodes by `entity_id` (an exported file sent back) costs
    one lookup per end.
  - Version rows, staged import rows, Merkle paths and import mentions are written as one
    statement per batch, not one per row.
- **Landing an update in FalkorDB reads nothing first unless a property was removed.**
  - Every updated node and relationship used to be read before it was written, to find the
    properties it had lost. Now only those whose history says they may have lost one are read. On
    the 100k round trip this took the landing from 45 s to 33 s.
  - On a key the platform owns, a read that times out even at its smallest width no longer leaves
    a removed property behind. The write of each entity it missed also returns what the entity
    still holds that it shouldn't, and those entities are written again with it removed. Other
    writes don't check: checking every write made the 100k landing 13% slower.
  - Each page's payloads are read once, and the native-key counts are taken in Postgres.
- **A large publish reads the draft once, and holds the graph's lock about a third less.** A
  publish of more than 200,000 changes goes through the draft a page at a time. It read every live
  head three times, once for the nodes and once for each kind of relationship, and read each
  entity's row on `main` twice, for the plan and for the gates. Now the node pass stages the
  relationships it reads, with their rows on `main`, for the relationship passes, and one read of
  `main` serves the plan and the gates. Each page's copies and their heads are written in one
  statement. At 500,000 + 500,000 the publish, and its lock, took 146–153 s instead of 232 s: 108 s
  in Postgres instead of 124 s, and 46 s of Python CPU instead of 112 s. Its memory still peaks
  while it builds the Merkle tree: 934–939 MB at 1,000,000 changes, against 901–917 MB before.
- **An import stages each row's payload once.** Each window rewrote its staged rows with their
  resolution, and so copied each row's whole payload again, about a kilobyte, into the table and
  the WAL. The payload now has a table of its own, `import_row_payloads`, written once, and the
  rewrite copies a narrow row: on a 100k round trip it takes 2.5 s and writes 184 MB of WAL, against
  13 s and 442 MB.
- **An Excel import is read a page at a time, off the versioning worker's loop.** A large workbook
  used to be parsed whole on the loop, stalling lease renewals and other jobs. It was also held
  twice in memory.
- **Imports into several drafts of one graph run side by side.** A window no longer updates the
  graph's own row, so two drafts' imports no longer wait on each other.
- **The versioning worker runs Python's garbage collector less often.** A job reads and writes rows
  thousands at a time. With Python 3.13's young collection every 2,000 new objects, each batch
  outlived two of them into the oldest generation, whose collections walk the worker's whole heap.
  The worker now starts with a young threshold of 50,000 (`GRAPHVER_GC_YOUNG_THRESHOLD`). On
  Python 3.13, a 100k + 100k round trip spent 8 s collecting instead of 47 s and took 168 s instead
  of 207 s, at the same peak memory. Production images run Python 3.15, where this hasn't been
  measured.
- **A landing or a seed reads its next page from Postgres while it writes the one before.** A
  window landed a page at a time, a streamed seed or rebuild, and a full seed's deep verify now
  read one page ahead, the first two on a second connection. FalkorDB's writes, and its other
  reads, stay in their order, and a time box, a failure or a cancel stops the read in flight. On
  the 100k + 100k round trip the landing took 18.0 s instead of 26.8 s and peaked at 459 MB instead
  of 540 MB, and a seed of a new key took 24.9 s instead of 27.7 s. At 500k + 500k a landing of
  1,000,000 changes took 148.8 s instead of 190.8 s, and a seed 119.7 s instead of 128.5 s
  (`GRAPHVER_PROJECTION_LOOKAHEAD`).
- **A full seed's deep verify reads FalkorDB 25,000 rows a page, not 5,000.** Each page sorts the
  whole key again: at 100k + 100k the verify took about 5 s of the seed instead of 14.6 s
  (`GRAPHVER_PROJECTION_VERIFY_SCAN_PAGE`).
- **Import and export tests now gate the merge.** The versioned-graph E2E job runs the import and
  export files named in `backend/tests/ci-import-export-e2e-files.txt` first, and a failure there
  fails the job. The rest of its list runs after them and stays informational.

### Removed

- `GraphChangesReviewDialog`, a review dialog nothing opened any more: Review & Save took its
  place.

### Fixed

- **A delete row from another environment no longer removes what the target changed since.** A
  row's `baseVersion` is checked only against versions the target holds, so a delete exported
  from dev removed the entity in UAT whatever UAT had done to it. Where the target never held that
  version, the row's values are now compared with the target's: if they differ, the row is
  refused as `changed_since_export` and the entity kept.
- **A view editor's column changes are saved.** Reordering, renaming, resizing or grouping a
  column in a draft was saved only for someone who could also manage the data source, though the
  server accepts the layout from anyone who may edit the view. A view editor's change showed on
  screen and was lost on reload. It is now saved for anyone who may edit the view in a draft they
  can write to. Someone who can't isn't offered the change: the column menu and the column's
  settings say why ("Only editors of this view can change its columns", or that the draft is
  someone else's), and sorting a column stays their own choice, on this device, as on Published.
- **A column's width no longer resets the view's default sort.** Resetting a column's width (a
  double-click on its edge, or the width chip) saved the layout without the view's default sort, so
  every column fell back to A → Z. Any layout change now keeps the default unless it sets one.
- **A duplicated entity stays under its parent after Save.** Duplicate placed every copy in its
  column as a saved placement. The reload after Save draws placements before links, so a copy of
  an entity nested under a parent showed as a top-level row at the top of the column until the page
  was refreshed. A copy is now placed only when its original sits apart from its parent (top level,
  or in another column); otherwise it sits under its parent, before and after Save.
- **Columns keep the order you give them.** A reorder could come undone:
  - Saving the layout re-sorted the columns by an older number, so the saved order, and what
    Publish merged, reverted the reorder. Publish now merges by the order shown and keeps a reorder
    made on Published.
  - Edit view could open with a layout up to a minute old and save it back over a reorder made on
    the canvas. After a remove and an add, it also numbered the columns wrongly.
  - Undoing an older column change restored every column as it was then; it now restores only the
    column that change touched.
  - Updating a template, or saving a view as one, took the order from where each column sat in the
    stored list, not from the order shown.
- **A draft's View draws the draft's own placements, opened fresh or switched to.** The canvas
  loaded a View before the draft's copy of its layout arrived, and nothing loaded it again once it
  had. So a fresh open of a draft drew what Published places, while a switch to it drew the
  draft's. A layout edit made before the draft's layout arrived was built on Published's, and could
  be saved over the draft's, dropping what it placed. The canvas now waits for the draft's layout
  before it loads. An edit made before then isn't saved, and a notice says to make it again.
- **A View opens with a page of what it places, not all of it.** Every entity a View's layout
  places loaded with the View, 100 to a request. An import that placed 180,000 new roots made each
  open send 1,800 requests before the View drew. A View now loads 2,000 of them (`PINS_LOADED`):
  the entities columns are anchored to first, then a placement from each column in turn, those
  placed by hand before those an import placed. The rest load from each column's Load more, and
  the column's total counts them. The check for top-level entities a View doesn't place waits
  until they have all loaded.
- **An import that puts a node under another parent moves it, instead of refusing it every run.**
  An edge row was matched alone, as an exact (source, target, type) or a new edge, while the write
  gate allows one parent per child. A file placing a child under another parent than the graph's
  was refused ("This entity already has a parent"), and a replace with a refused row deletes
  nothing. So a periodic replace of an external graph enabled for version control, by
  `prop.<name>` with bare `source_entity_id`/`target_entity_id` edge rows, changed nothing, run
  after run.
  - A containment row places its child, by its type's direction: in its parent, by its type, and
    nowhere else. A child elsewhere is moved, as "Move to" moves it, and its other links go. A
    child an earlier row of the file placed elsewhere refuses the row, naming that row
    (`placed_already`).
  - Every other edge row matches one edge per (source, target, type): of the parallel copies an
    enable kept, the lowest id, every run. A view-scoped replace now deletes the copies no row
    matched, as a whole-graph replace does.
  - A restructure that passes through a loop on its way lands. A containment row the gate refuses
    for a loop or a second parent waits until the rest of the file is in (in a replace, until its
    deletes are done too), then is tried again; one refused again names the loop.
  - By `prop.<name>`, an edge end whose `source_entity_id` names no node is read as the property's
    value, so an edges-only file finds its ends.
  - An edge row needs only its type and ends. One without properties leaves the matched edge's as
    they are, in add/update and replace alike, and the same file again writes nothing.
  - The job's summary counts what changed the structure: `moved`, `linksRemoved`,
    `parallelCopies`, `heldBack` and `landedOnRetry`. `docs/versioning/08-import-export.md` §3g has
    the rules and every case.
- **Writes judge containment by its type's direction.** A `CONTAINS` edge points parent → child,
  and a `BELONGS_TO` edge, or a containment type the ontology declares child → parent, points the
  other way. The write gate, its loop check, moves, deletes and the parent rule took every link's
  target as its child. So in a `BELONGS_TO` hierarchy every child after a parent's first was
  refused as a second parent, and a deleted container left its children behind. Parent → child
  graphs are judged exactly as before.
- **A large import's batch writes cost what their batch holds, whatever Postgres plans.** Recording
  a window's resolutions and swapping the draft's heads each join a batch of 5,000 to a table that
  grows during the job.
  - Planned with statistics taken as the job began, which say the job and its draft hold nothing,
    each batch read every row written before it. In a 1M-row import, the heads' swap alone spent
    22.5 s and read 2.1M blocks finding nothing.
  - After five runs, Postgres may keep a generic plan that takes each batch for 10 rows. Under it,
    recording the resolutions compares each batch with itself, 5,000 × 5,000 rows: 180 s of a 100k
    import, where it now takes 2.5 s.
  - Both writes are now upserts on the primary key, each row finding its own in the executor
    whatever the plan. The reads probe one key per row, the check for an entity's earlier row is
    planned for its values each time, and `import_rows` is analyzed once a job's rows are staged.
    `test_batch_statements_bounded.py` runs each statement under the plans that trapped it and
    bounds the rows it reads.
- **A seed or rebuild of a large graph no longer slows down with its history.** It keys each
  relationship by its ends as main had them at the pass's seq, and read each end from every version
  it ever had on main. After a first load and four round trips on a 500k + 500k graph, each page's
  ends took 24 s, and the seed was still running after 17 minutes. An end is now read from main's
  heads, from the log only when main changed it since, and the seeds before the next two round
  trips took 143 s and 158 s.
- **A publish job that finds the graph busy waits its turn**, up to ten minutes with backoff,
  instead of failing and handing its draft back. Several imports that publish themselves into one
  graph now all land.
- **The versioning worker no longer keeps each import's change list in memory.** After an import
  it builds the draft's change list and saves it for the web processes, which read it from
  Postgres. It also kept a copy, which nothing in the worker reads: for 200,000 changes, over
  100 MB taken from the jobs after it. Three 100k + 100k round trips in one process peaked at
  744 MB instead of 879 MB. An import that publishes itself builds one only when its publish is
  skipped and its draft waits for review.
- **An import no longer runs without its ontology when the ontology can't be read.** A failed read
  was taken for "no ontology", so a management-database blip as an import started skipped the
  type gate and the team keys. The read is now waited out, as the node identity's is, and an
  outage that outlasts the wait fails the job, which can be resumed. The import template and
  record schema go without the ontology instead.
- **A reconcile no longer rewrites an entity whose payload holds a number jsonb spells
  differently.** Postgres keeps a JSON number as `numeric`, so `1e16` reads back as
  `10000000000000000` and `-0.0` as `0.0`. A seed or rebuild fingerprinted what it wrote from the
  payload it read back, while every later reconcile compared against the hash Postgres stores, so
  each one wrote such an entity again. Both now use the stored hash.
- **An edit of an entity holding a number like `1e16` or `-0.0` now lands.** Postgres gives such
  numbers back spelled differently (`10000000000000000`, `0.0`), so the hash of what an edit read
  never matched the one the entity's head stored. A second edit of the entity, an import over a
  draft's own edit of it, and a pull into a draft that had edited it were retried until they failed
  with 503 `lock_busy`. A head that misses is now read back once: if it still holds what the edit
  read, the edit lands, and if it changed meanwhile, the edit is retried as before.
- **Trying an export again after it failed to start no longer starts a second one.** When the
  answer to starting an export was lost, the export may have started all the same. The dialog now
  sends the same key when it tries again, and the server answers with the export it started.

### Upgrading

- **`20261205_1000_gv_heads_identity`** adds six nullable columns to `graphver.entity_heads`,
  `graphs.heads_identity_at`, and a trigger that fills the columns for a writer that doesn't (a
  rolling deploy). It also sets the heads partitions' fillfactor to 70. It builds no index itself.
  The versioning worker builds the four partial indexes online, partition by partition, and fills
  the columns of existing graphs' heads in the background. Until a graph is done, its imports look
  entities up as before.
- **`GRAPHVER_HEADS_INDEX_READS=0`** sends every read this release moved onto the heads back to
  the version log: the lookups by key, and the reads of an entity by id as of a commit.
- **`GRAPHVER_GC_YOUNG_THRESHOLD`** (default `50000`) is the young-generation garbage-collection
  threshold the versioning worker sets at start-up; `0` leaves Python's own.
- **`20261206_1000_gv_import_payloads`** creates `graphver.import_row_payloads` and lets
  `import_rows.raw` be NULL, a catalog change. An import staged before it finishes as before. A
  worker from before this release can't read the rows of an import staged after it. If it takes
  over such an import while windows remain, it fails the import at its next window. If it takes
  it over after them, it reads the rows as empty: the import places none of its new nodes in its
  view and reports none of its refused rows. Don't run older workers beside this release while
  imports run.
- **To roll back to the release before this one**, first stop this release's versioning workers
  (each makes `import_rows.raw` nullable again as it starts), then run
  `python -m backend.scripts.upgrade downgrade --revision 20261205_1000_gv_heads_identity`, then
  start the older release. The downgrade copies the staged payloads back into `import_rows.raw`
  and drops `import_row_payloads`, so imports in flight carry on under the older workers. It
  keeps `20261205_1000_gv_heads_identity`: its trigger fills the heads' identity columns for the
  older release's writes.
- **Postgres's WAL settings matter for bulk imports.** With Postgres's defaults (no WAL
  compression, a checkpoint every 1 GB of WAL), the import and the publish of a 100k full update
  wrote 3.9 GB of WAL and forced eight checkpoints. With `wal_compression=lz4`, `max_wal_size=4GB`
  and `checkpoint_timeout=15min` they wrote 1.8 GB and forced none, and took 6% and 8% less time.
  The `docker-compose.yml` Postgres and the scale workflow's now run with those settings; a
  deployment's values are in `docs/INFRASTRUCTURE_LAUNCH_SCALE.md` §5.2.
- **A projection pass reading ahead uses the versioning pool's overflow.** Its second connection
  comes from `GRAPHVER_POOL_MAX_OVERFLOW` (5 by default), which a worker process used to open
  rarely; the pool's ceiling is unchanged. Past that many passes at once in a process, a pass
  reads each page when it needs it. `GRAPHVER_PROJECTION_LOOKAHEAD=0` turns reading ahead off.
- **`GRAPHVER_PROJECTION_VERIFY_SCAN_PAGE`** (default `25000`) is the rows a page of the full
  seed's deep verify reads from FalkorDB. Larger pages sort the key fewer times and hold more in
  memory.
- **Both can be set live.** A system administrator turns reading ahead off or on, and sets the
  deep verify's page from 1,000 to 100,000 rows, for the platform in Admin → Versioned graphs →
  Settings → Updates & loading (**Read ahead while writing**, **Items per check step**). The worker
  uses a change on its next pass, with no restart. The two variables give only the defaults; a
  page size outside 1,000 to 100,000 is held to the range.

### Known limitations

- **A publish still holds the graph's lock from start to finish**: 28–31 s for a full update of
  100,000 + 100,000, and 146–153 s for one of 500,000 + 500,000. Other publishes and merges into
  that graph wait. Saves into drafts and reads don't.
- **A publish of 1,000,000 changes peaks at about 940 MB** in the versioning worker, while it
  builds the commit's Merkle tree.
- **An Excel file parses about nine times slower than NDJSON**: 200,000 rows take about 27 s,
  against about 3 s for NDJSON and 5 s for CSV.
- **A property an older projector left on a FalkorDB node or relationship stays there** through
  updates that keep the entity's property names, since those updates no longer read the entity
  first. It goes when the entity next loses a property, or with a rebuild seeded into a new key
  (Rebuilds and moves too on).
- **FalkorDB clamps an integer past 64 bits** to 9223372036854775807, and jsonb gives a float of
  2^63 or more back as an integer. On a relationship, a full seed's field check then reports the
  difference and the seed doesn't publish the key; reads keep going to Postgres.
- **At 500k + 500k, two reads cost what the graph's history holds.** Every verify counts the live
  relationships by joining their heads to the whole partition of relationship versions: 3–10 s,
  and 48 s from a cold cache, against 0.5 s at 100k + 100k. And once Postgres's
  statistics know a window's size, the window's first page of node versions, and of relationship
  versions, reads past all of the graph's earlier versions: 9.4 s and 5.7 s.
  `docs/versioning/09-scale-limits-and-roadmap.md` §10, Further work, items 9 and 10, has where to
  start.
- **A replace may delete before it refuses a row it held back.** Before deleting, it refuses the
  held rows whose loop the links its own rows matched close. A loop it can't see from there,
  through links outside the replace's scope or one two held rows close together, is found by the
  retry after the deletes. That row is refused then, and an import that publishes itself leaves
  its draft for review.
- **A trace read from a version's state, and the roll-up deltas a landing computes, still read
  every containment link's target as the child** (`_containment_ancestors`,
  `_containment_descendants`). In a `BELONGS_TO` hierarchy they read the containment upside down;
  writes and imports judge it by direction.
- **A target older than this version refuses a package's container rows.** It doesn't know
  `_op: ensure`, lists those rows under Needs fixing, and imports the rest.
- **Removals are carried only from a View's earlier package exports of the same data source**, the
  last 20. A deletion made before the View was first exported as a package isn't carried; delete
  it in the target by hand.
- **The forecast is of the target as published.** A draft opened there meanwhile isn't counted,
  and a package past 10,000 rows, or a file past 8 MiB, isn't previewed.

## [Unreleased] — A place to start, people to ask, and data you can trust

Before this, someone without a workspace had nowhere to try anything; a workspace was asked for by
email; nobody could ask the people behind a view or a data source a question in the app; and a data
source said what it was called and nothing else. Now there is a Playground to build in, a guided way
to ask for a workspace or for data, questions and answers on views and data sources with people's
profiles, and data sources that say what they are, who looks after them and whether to trust them.
Every new capability ships behind its own switch, off by default.

### Added

- **The new Graph canvas** (`graphExplorerEnabled`, preview): Graph views open on the top-level
  entities alone, and each opens in place.
  - **Containment you can see:** an open entity's children are drawn inside it, level after level
    (domain, system, application, container, table); a table lists its columns as rows. **Tree**
    hangs the same open entities below their parent on lines instead — one switch, nothing closes.
  - **Every relationship, at every level:** what you open brings its relationships with it.
    Lineage arrives rolled up to what is drawn, and the view's other relationship types —
    ownership, usage, references and so on — each come in their own colour, dotted, with a badge
    naming them when lit, landing on the nearest card drawn for each end. Lines between the same
    two cards spread apart. The **Legend** lists what is on the board with counts; you can hide a
    kind, show it alone, or show them all again, and it is kept for you per view. Lines now show at
    rest: the board has its own **Display › Edge density** (On hover, On click, Adaptive, All
    edges), Adaptive by default — the Context View keeps its own.
  - **Islands, an outline you read top down:** each open entity is headed like a summary card —
    its glyph, its name in a deep shade of its type's colour, "Domain · 8 systems", the flows
    crossing its edge as pills ("240 in", "1.2k out"), its owner and tags, Focus inside, Details,
    its menu and the pill that closes it. Below the header sits what it holds closed, on shelves up
    to six across (linked ones in their lineage's order, sources first), and below that what is open
    in it: tables listing their columns side by side, and each open entity as a band as wide as what
    holds it — so opening one never leaves holes around it, and a six-level dive reads as one tidy
    page. An open domain is a region tinted in its type's colour, an open system a raised panel on
    it; from the third level down an open entity is a section — a rail in its type's colour down its
    left side and the faintest wash — so deep levels read like an outline's indents, never as boxes
    in boxes. An open entity holding only one open entity is one island with it, its header naming
    both ("Payments Hub › payments-hub-events"); a click on a name opens that level's menu. What a
    container does not draw is a small stack of cards ("+28 more tables · Show more").
  - **Flow:** the board laid out by its lineage alone, as a lineage tool would — no container is
    drawn; what an open entity holds stands in its place, every card in one layering from sources
    on the left to consumers on the right, each container's cards kept together in a column, and
    the cards no lineage links in a grid below. Each card names where it sits
    ("Finance › Payments Hub"), and a click on a name opens that level's menu, to close it or focus
    inside it. Each column is headed, as the Context View heads its layers — Sources, each stage,
    Consumers, and the cards no lineage links — with how many cards it holds. While lineage is
    still landing nothing jumps: what you open appears where it was, and the board settles once,
    in one glide. **Islands | Flow | Tree** sit on one switch, and a
    view's default can be any of them.
  - **Diving deep, no dead ends:** in the Tree, siblings read in their lineage's direction and
    lines that run back along a lane, or between lanes, follow the empty gaps between lanes rather
    than crossing cards. An open container that is empty or failed to load says so on its card
    ("Nothing inside", "Couldn't load · Retry"). A container showing as many children as a window
    may says "Showing 200 of 1,240 · Focus inside" — and focusing inside shows them all. Open
    containers past what a restored board loads up front load as they come into view. Focused
    inside, the entities nearest the scope are the first shown at its edges, and chips past 24 on a
    side fold into one "+37 more" chip that keeps their lines.
  - **A Tree you can present — an org chart:** every depth has its own lane, named at the board's
    left ("1 Domains", "2 Systems", …). With nothing open, the top level is a grid of its domains —
    the estate at a glance. An open entity becomes a summary card — larger, its name on a wash of
    its type's colour, and a row of figures: how many it holds, its lineage in and out, its owner
    and tags — with what it holds hanging in one row below it, centred under it, on branches that
    shade from its type's colour into each child's ("Finance · 8 systems · 1.2k out" — the flows
    crossing its edge, whatever is drawn inside it). A row keeps what is open and, beside it, the
    two closed cards nearest it; the rest fold into a deck at the row's end ("+5 more systems"), a
    small stack of cards that lists them, to show one in the row or open it — and what you select
    or go to is never folded. The tree packs tight, a closed card right beside an open one,
    whatever hangs below it, so a six-level dive fits one screen.
  - **One card language, after the Context View's:** every card carries a bar of its type's colour
    down its left edge, and washes from the left when pointed at or selected. While a hover lights
    an entity's lineage, every card it does not reach steps back (the containers around where you
    are stay lit). At rest, a line between siblings — in one island, along one row — reads as
    usual, and a line that crosses the board stays quiet until you point at or select one of its
    ends, so the board's structure is what reads first — as a plain hairline, not a dashed one.
  - **Where you are, and getting there:** pointing at a card lights the containers around it —
    each island rings and its header's bar and name turn the accent, as does a section's rail; the
    Tree lights its route down from
    the top and the lines below it, and in Flow the names on its path light — and pointing anywhere
    inside an island lights that island. What you select keeps its place lit, and a trail at the
    top of the board names where it sits ("Finance › Payments Hub › payments-hub-events ›
    s3-prod"): pointing at a step shows it on the board (its island, its Tree branch, or in Flow its
    cards wherever their columns put them), and a click selects it and goes there. **Going to an
    entity** — the drawer's Locate, a search hit's Show on canvas, a step of the trail — now always
    arrives: the board backs out of a focus that leaves it out, opens the way down, widens a window
    that hides it (the 40th of 1,200 tables included) or, past a window's cap, focuses inside its
    container; then it centres on it, and stays on it while the board settles around it.
  - **The structure beside the board:** a panel at the board's left lists everything loaded as a
    tree — every top-level entity, and under each open container all it has loaded, by name, with
    how many each holds and what is not loaded yet ("Load 38 more"). It and the board are one:
    opening or closing a row opens or closes the card on the board (and the other way round); a
    click selects an entity and goes there; pointing at a row lights it on the board, and pointing
    at a card lights its row and the rows above it; a bar marks what is in view, and what lies
    behind a "+N more" or outside where the board is focused says so. A search keeps what matches
    and what holds it. It works from the keys alone (↑ ↓ Home End, → ← to open, close or step,
    ⇧→ for the next level, Enter to go there, Space to add to the selection), can be resized, and
    hides from the toolbar's first button.
  - **Calm:** opening one entity moves only what it must, gliding (in Islands, it opens below the
    closed cards beside it, and those after it move up a place); zooming changes only how
    much each card says (far out, the board reads like a map of titles) and never opens, closes or
    moves anything. Switching between Islands, Flow and Tree morphs the board rather than redrawing
    it: every card glides straight to its new place — into an island or out of one — while the card
    you selected (or the one in the middle of the view) holds still on screen, the camera moving on
    the cards' own curve. On a big board the cards nearest the middle of the view glide and the
    rest move at once; with reduced motion, nothing glides.
  - **At scale:** a container shows its first 12 children and a "+N more" tile; its first page
    loads as it opens (or while the pointer rests on its chevron); **Open level** opens the next
    level of everything shown, pausing every 2,000 entities.
  - **Lineage:** the flows between what the board shows, landed on the card, row or "+N more" tile
    that stands for each end — one line per pair, as heavy as the flows it carries, dashed where it
    sums them up; flows into children not loaded yet reach the container's "+N more". A container's
    children read in their lineage's direction, sources first, and keep that order once it has
    landed. Pointing at a card, a column or a line lights its lineage — upstream and downstream in
    the lineage colours — and steps the other lines back; a click opens it in the relationship
    drawer. Lines follow Display › Edge density (On hover by default: ports mark where lineage is),
    Line weight, Line motion and Direction.
  - **Focus inside** a domain, a system or any container that holds more containers (its card's
    hover tools or menu): the camera dives in and the board becomes what it holds, with a path to
    step back out (`Graph › Finance › Billing`). Lineage with the rest of the graph waits at the
    board's edges as chips — "Operations · 500 flows in" on the left, what flows out on the right —
    and a click on one goes back out to it.
  - **Arranged by hand, and kept:** drag a card (a frame by its header) and it stays where you let
    it go — what was in its way steps aside, and its frame grows to hold it; **Arrange › Tidy up**
    puts everything back in line. What you open, focus inside and move saves itself as you go, for
    you, and a reload brings the board back as you left it. Editors can **save the board as the
    view's default** — what everyone who hasn't arranged it first sees — and anyone can go back to
    it (`PUT /views/{id}/arrangement`, on the published view).
  - **Cards that say more:** each card carries its type's glyph, its name, its type and the system
    it lives in ("Table · Snowflake"), and — only where the entity has them — its owner and tags;
    a pill says how many it holds ("25 ›") and opens it. A table's columns show what kind of value
    each holds, its type as the source names it (`decimal(15,2)`) and a mark on personal data.
    Hover tools sit on a card's top edge; ports are small knobs where its lines meet it.
  - **A map when zoomed right out:** past a fifth of full size, the board is read by a few blocks —
    each domain (Islands), each level (Tree), each column of Flow — tinted over what they stand for,
    their labels placed as a map's are (the biggest first, never one over another), saying how many
    entities each holds; pointed at, what flows within it, in and out. A click flies into a block,
    near enough to read.
  - **Readable when zoomed out:** where a deep board sits, names keep about 11px on screen and the
    rest steps back. A zoom pill (− 85% + · fit), a legend of what the lines and ports mean, and a
    foldable map that flies to the card you click sit at the board's corners; the switch reads
    **Islands | Tree**.
  - The harness estate carries relationships beyond lineage (domains sharing with domains,
    applications using applications, tables referencing tables), and its `dive` fixtures open six
    levels in Islands and in the Tree and fail unless every level draws its relationships at rest.
  - A harness (`npm run harness:graph`) drives it over a generated estate of millions of entities
    with real pointer presses, and fails on overlaps, cards outside their frame, a zoom that moves
    anything, lineage that reads right to left, or a hover that touches cards it does not light.
  - **Measured at scale:** `npm run harness:graph:scale` runs the board's production build over a
    scale estate of about 5.3 million entities — containers of 100,000 and 10,000 children, a type
    that contains itself thirty levels deep, folders with two parents, a containment cycle — opening,
    showing more, focusing inside, going to entities, opening levels and 300 random steps, and holds
    every settled step to one no-overlap gate (no two siblings overlapping, children inside their
    frame, no card drawn twice, every card exactly where the layout put it), recording how long each
    step took, the longest task, memory and what the board did; a `graph-scale` workflow runs it on
    every change to the board. `backend/scripts/bench_board_scale.py` seeds the same estate into
    FalkorDB (its Python port held to the harness's by a golden sample) and times the board's
    requests at 1, 4 and 8 readers with their plans, replies cut at the row cap and memory, plus
    the measurements the back end's scale work rests on (`--spikes`).
  - **The back end measured as the board asks:** the FalkorDB benchmark now sends the board's own
    requests — search as the board searches (pages of 1,000, the containers of every match and the
    path to each, and the first search after a write, which pays to read every label again) and
    child batches as the board batches them — and `--profile` keeps the plan of every statement
    the board sends, with each step's own time, by request. Its spikes measure what the back end's
    scale work rests on: the top level read from a stored count of parents, ancestor chains from
    whole paths only, a type's pages in the order the database stores it, and five ways of
    finding names by their words and word starts, each checked against the exact answer, with
    what it costs to build and to hold.
  - **The benchmark's small reads, as production pays them:** before a query the provider reads
    its graph's generation off the job-bus Redis, at most every two seconds and for at most a
    quarter of one. The benchmark ran with no bus, so that read waited out its bound, and every
    read after two quiet seconds paid 250 ms that production never pays: a 300-child page read
    270 ms instead of 13. The benchmark's cache Redis now stands in for the bus.
  - **Names for the board's stored helpers, and a name's words:** a graph's nodes will carry their
    child and parent counts, a parent's generation and the words of their name (`gxCc`, `gxPc`,
    `gxGen`, `gxAlt`), with a `_GVHelperMeta` stamp saying whether readers may trust them. The
    names are reserved before anything writes them: never shown as properties or in a change's
    rows, never stripped by a write, left out of a source graph's history copy and of an identity
    merge, and staked on each graph with the platform's other names. A name's words are split the
    same way in Python and TypeScript (`order_items`, `orderItems` and `ORDER ITEMS` all hold
    `order` and `items`), held to one set of shared cases.
  - **The projector keeps the board's helpers:** on a graph the platform owns, each statement
    that adds or removes a containment relationship, or a node that holds one, keeps the counts
    in that same statement: a relationship is counted where it is made (a re-sent one counts
    nothing), each one deleted is counted once, a node's containment is released before it goes,
    and a renamed, re-keyed or re-typed child moves its parents on a generation. Every node
    written keeps its name's words. Which relationships contain is the graph's ontology's. A
    customer's graph, and a pass that could not read its ontology, are written exactly as before.
    A full replay, an owned graph written without the helpers, a statement held from before them
    and a confirmed source change mark them doubtful, so readers will count live until they are
    written whole again. Nothing reads them yet.
  - **The board's helpers written whole, and trusted:** the projection lane looks over the keys
    the platform owns every two minutes (`GRAPHVER_HELPERS_SCAN_SECS`; 0 turns it off), on one
    worker at a time, and writes the helpers of each one readers may not trust yet: a key seeded,
    rebuilt, adopted, loaded or moved, one whose ontology's containment changed, and one written
    without them. It goes a window of node ids at a time, each under the graph's own projection
    lock and only while no version waits to be projected, pausing as long as each window took so
    reads come first; a restart goes on where it stopped. Past the last node it checks every node
    holds its counts, makes the parent count's index, and marks the key ready in one statement,
    only while nothing has marked it doubtful since. A customer's graph, a fork's, one in the
    trash, one being built beside its key and one whose version control is still being enabled
    are never written. `python -m backend.scripts.backfill_board_helpers --graph-id …` does one
    graph now. Nothing reads them yet.
  - **The board's helpers doubted at once, checked hourly, and one rule for readers:** once an
    hour the projection lane checks each key whose helpers readers trust against a recount: a
    thousand of its nodes drawn at random (each one's counts, generation and name's words), then
    that every node holds its counts. A difference means something wrote the key behind the
    projector's back without saying so: the key is marked doubtful, its readers and every cached
    read of its data source are told at once, the drift is counted (`graphver_helpers_drift_total`,
    which should stay at 0) and the helpers are written whole again. A pass that keeps other
    helpers than the stamp's (the ontology's containment changed) doubts them too, and any mark
    that turns a stamp readers trusted tells them. Readers will take the helpers by one rule: only
    from a stamp that trusts them for the containment types they count by, and never while
    `GRAPH_HELPERS_READS=0`, which sends every read live without a deploy. The watermark
    (`GET …/watermark`) says whether a graph's reads take them (`helpers: {ready, version}`).
    Nothing reads them yet.
  - **The board's helpers count children, not relationships:** a container that holds a child
    through two containment relationships — two containment types between the same two entities,
    or a parallel copy left from before the projector merged them — has that child once, as the
    board draws it and as the graph's own traversals count it. Stored, it counted twice: the board
    would have offered "+1 more" that no page fills. A relationship now moves a count only where
    it is the first containment between its two entities (made) or the last (deleted): each
    statement reads how many join them before it writes. The backfill and the hourly check
    recount the same way. The helpers' version moves to 2, so a key written under the first
    meaning is written whole again before readers trust it. Nothing reads them yet.
  - **Child counts read, not counted, where the board's helpers are trusted:** every read that
    says how many children a container has — the top level, a container's page, the board's
    batches, an entity's details, a type's page and a trace's entities — took each count by
    walking that child's own children, row by row. On a graph whose helpers readers may trust,
    each count is now the stored one; anywhere else, and the moment the helpers are doubted, it is
    counted as before. A doubt also drops the graph's cached reads twice — at once, and again
    eleven seconds later, by when every reader has read it — so no cached page outlives it. Each
    read answers what it answered, except where a container holds the same child more than once
    (a parallel copy, both spellings of a containment type): its page and its children list
    (`GET /nodes/{urn}/children`) could count that child's own children more than once, where
    the stored count, like the top level and an entity's details, takes each child once.
  - **The top level found by its stored parent count, where the board's helpers are trusted:**
    the top level read every entity of every type and walked each one's parents to keep those
    with none, then did it all again for the total: the slowest read the board makes. On a graph
    whose helpers readers may trust, each type's top-level entities are now looked up in the index
    of their stored parent count, and the total in the same index; anywhere else, and the moment
    the helpers are doubted, the top level is read as before. A type first written after the
    helpers gets that index from the projector before its first entities are written. With no type
    named (the board's own request), the top level also counted the platform's own bookkeeping (a
    graph's projection record, the helpers' stamp) in its total, and gave it a place on a page
    where it could not be shown; on either path it now leaves them out.
  - **A page's lineage read without walking all of its containers:** a page of children read the
    lineage between them by walking every relationship of each child and keeping the lineage
    ones, so a container on the page walked all of its own children to find a few lines; it now
    walks only the lineage relationships, in every spelling the graph holds them. And a batch of
    pages (the board opening many containers at once) paid for its deepest page: each page is now
    read only as deep as it starts, and a batch too big for one reply is split rather than cut
    short.
  - **Where-is-this answered without building every way up:** the chain of containers above an
    entity (what traces, exports and the board's placement read) was found by building every
    prefix of every upward path and sorting them all to keep the longest. On a graph whose child
    and parent counts are trusted, only the ways up that can be the longest are built: those that
    end at a top-level entity, at the walk's depth limit, or back at an entity already passed (a
    containment loop). The answer is the same, through loops too, except where an entity's longest
    way up comes back round to it: the graph store listed that loop back to front, and it now
    reads the right way round.
  - **Replies the graph store cuts short are counted, and the board's batches keep below the
    cut:** FalkorDB returns at most `RESULTSET_SIZE` rows a reply and drops the rest without saying
    so. The server's setting is now read when a graph is first reached; a reply that reaches it is
    counted (`falkordb_replies_at_row_cap_total`, by statement) and logged once per statement every
    10 minutes; and the children batch cuts its statements so that each reply stays below it. On a
    server set below 10,000, a batch's pages could come back scrambled.
  - **The Types tab's counts are live, and a draft's own:** each type is counted when the tab opens
    (`GET /types/counts`; FalkorDB counts a type without a scan), where it showed the statistics
    collected in the background, which lag behind edits and ignore a draft. In a draft the counts
    take in what it created and removed, marked "≈" where some of its changes can't be accounted
    exactly. Where the server can't count cheaply, the statistics answer, as before. The
    statistics' tag counts are now whole: on the stock image they stopped at 10,000 tagged entities.
  - **A large type is listed in the order the store keeps it:** in the Types tab, a type of 25,000
    or more is paged by a cursor in the order FalkorDB keeps it (`POST /nodes/page` with
    `order: "stored"`), where every page by name sorted the whole type on the server first. A page
    reads a window of ids at a time and costs the same wherever it falls in the list. The list says
    how it is ordered, and its find box still finds by name. A draft with changes of its own, and a
    graph read from version control's tables, answer by name and say so, and the tab lists by name.
    Every page now says how it is ordered (`order`, `nextCursor`).
  - **The board keeps the server's order:** a container's children and the top level are ordered
    as the server pages them (by name, character by character, then by id; an entity with no name
    last), where the board sorted naturally and ignored case. A window now always shows the first
    of the server's pages, and a page that lands later never moves what is drawn. Names with
    capitals or digits sort differently than before: capitals first ("CRM" before "Campaigns"),
    and digits one by one ("Billing 12" before "Billing 3").
  - **A big container's pages cost the same wherever they fall:** where the board's helpers are
    trusted, a container of more than 2,048 children is listed in a sorted set on the cache Redis,
    in the order the server pages it, and a page is read from there, by position or by cursor,
    then its children from the graph by id. A page of a 100,000-child container now takes about
    4–6 ms anywhere in it, where the server sorted every child first (about 190 ms at position
    50,000). A set lists only a container whose pages it gives exactly as the server does: every
    child with a name of its own, held once, under one type. It carries the container's
    generation, so after any change to which children it holds or how they sort, the next page is
    read from the graph and the set is built again in the background. Without a cache Redis, or
    while it fails, pages are read from the graph as before.
  - **The board helpers' backfill finishes on large graphs:** it wrote each window's name words
    by finding every node through a scan of the whole graph, once per node, so on a large graph
    it never finished: it timed out on a graph holding a folder of 100,000 entities, which now
    takes 12 seconds. Each node is now found by its id.
  - **The benchmark times the board's reads on its helpers:** `--helpers` writes the board's
    helpers whole before anything is timed, as the keeper writes a platform key's, and
    `GRAPH_HELPERS_READS=0` times the same graph's reads live. The Types tab's rows are asked as
    the tab now asks them: counts by type, and a large type's pages 50 at a time in stored order.
    At `--roots 10` (731,822 entities), one reader, with helpers against live: the top level's
    pages 8–12 ms against 3.3–6.5 s; a 100,000-child container's pages 10–14 ms anywhere in it
    against 50–210 ms; the Types tab's counts and pages 2–4 ms (1.7 s, 0.4 s and 0.9 s as it asked
    before). Still over PS3's targets: a batch of 50 parents (350–540 ms against 60), ancestor
    chains (70–140 ms against 30) and a 300-child page (11–16 ms against 8). The helpers add 59 MB
    (+8%). A top-level page that lists fewer entities than the estate holds there now fails
    rather than counting as fast: on a graph reloaded from disk it came back empty, because
    FalkorDB 4.18 loses the zeros its indexes held when it reloads them.
  - **The top level stays whole when FalkorDB loads a graph again:** before 4.22.3, FalkorDB
    loses an index's entries of 0 whenever it builds the index again from disk: on a restart, a
    failover, a replica's full sync, or a copy of the graph (FalkorDB #3512). The top level found
    by its stored parent count was looked up in such an index, so after a restart it came back
    empty, and the board with it. The server's FalkorDB version is now read when a graph is first
    reached, and read again from the new master after a failover. The top level is looked up in
    the index only on 4.22.3 or later (not 6.x, which still loses them), and then from the master.
    Anywhere else, or while the version can't be read, each type's top-level entities are found by
    walking their parents, as on a graph without the helpers and at about that cost (seconds on a
    large graph). Each such read is counted (`falkordb_roots_read_live_total`, by why), and logged
    once every 10 minutes with the version found. The benchmark says which way it read the top
    level, and loads another FalkorDB module from `FALKORDB_MODULE`.
  - **Each type's names indexed by their words, for the board's word search:** on a graph whose
    helpers the keeper writes, each type now gets a full-text index on its entities' name words
    (the helpers' split words), with no stemming and no stop words. The keeper makes it once the
    helpers are written, and at its hourly check on any type that has none (a graph made ready
    before, a type new since, an index dropped). It never waits for the index to fill, and the
    helpers' readiness never waits on it: if the index can't be made, that is logged and tried
    again at the next check. Nothing reads it: asked for a word start, it can leave names out
    without saying so (it reaches only the first 94 words a start begins, and words of deleted
    names keep their places for a while — `docs/search-engine/S0_FINDINGS.md` §18). Reading it
    exactly needs a list of the words that exist, a follow-up. On FalkorDB 4.22.6, at
    `--roots 10` (731,822 entities), the 573,000 tables' index fills in 6–8 seconds in the
    background, lookups by urn are as fast meanwhile, and every type's index adds 7 MB to a
    592 MB graph.
  - **Search by words, on the back end:** a search can ask for entities by the words of their
    name (`match: "fulltext"`, on the name only): every word typed starts a word of the entity's
    own name, whatever its case, a name split at spaces, punctuation, `snake_case`, `camelCase`
    and digits, so `ledg ent` finds `ledger_entries` and `LedgerEntries`. It reads the words the
    helpers keep of each name, tested in each statement, so its answers and its count are exact
    for word starts of any length. It costs what a search by Contains costs: each type's index of
    the words isn't read yet (above). On a graph whose helpers aren't trusted, each word matches
    anywhere in the name instead, and a note says so. By relevance, names with exactly those
    words come first. The stub provider answers it by the same rule. A draft's Review takes
    main's answer for the entities the draft changed, and says so; a bulk edit checks its matches
    again by Contains, each word anywhere in the name.
    Rules, their counts, Connections searches, paths and the capped engine refuse it, as view
    rules already did. CI's live job checks every answer against the Python reference, page by
    page, and that no statement asks a full-text index.
  - **Search by words on the board:** the new Graph canvas's search box now finds entities by the
    words of their names: Look in is Name and Match is Words, so `ledg ent` finds
    `ledger_entries` however deep it is. A description's, a tag's or a property's words are a
    Look in away, by Contains; on the board both menus show to every reader, marked once changed
    from Words in names, and Clear goes back to that. When the graph's names aren't kept as words
    yet, so the answer matched each word anywhere in a name, an amber dot on Match says so and
    its menu says why. The structure navigator, which shares the box, lists what is loaded as the
    search matched it. Words is offered only in the board's box and, for a search that already is
    one, in Refine; the other canvases' boxes are unchanged. When a search of several words finds
    nothing, it offers no Contains (that would look for the text whole, not more of it). The
    harness answers it by the same rule, and the front end's word matching and the note's words
    are held to the back end's by shared cases.
  - **The batch's target, restated:** PS3 set a batch of 50 parents' pages at 60 / 150 ms
    (p50 / p95). Measured on FalkorDB 4.22.6 at `--roots 10`, with the helpers and one reader, a
    batch takes 609 / 788 ms on a freshly seeded graph and 448 / 624 ms on the same graph loaded
    from disk. FalkorDB answers its statements in about 206 ms of a median 517 ms; the rest is the
    provider building up to 5,000 whole entities in Python. With the maintainer, the target is now
    700 / 910 ms, the larger of each plus about 15%, and `board_budgets.json` says what it was and
    why. The benchmark reads its targets from that file instead of a copy of its own, which had
    drifted from it.
  - **The board's reads at 5 million entities:** the benchmark's whole estate (5,326,381
    entities, 6,129,904 relationships) on FalkorDB 4.22.6 with the helpers, one reader, warm,
    p50 / p95 ms: the top level's first page 14 / 16 and a page at a cursor 10 / 13; a
    100,000-child container's pages 13–16 / 20–24; a batch of 50 parents 564 / 611; a type's
    pages 4 / 5; cold ancestor chains 89 / 101; a 300-child page 14 / 123 (the slow one holds
    a table 20,000 lineage relationships point at); a search by words 24–31 s, as its index
    isn't read yet. Writing the helpers took 18 minutes and added 5–6% memory. Loaded again
    from disk (43 s), each type's roots read from the index equal a live count.
    `board_budgets.json` keeps the run as `baseline5m`, and `docs/TESTING_AND_CI.md` says how
    to run it. The benchmark now waits out a long save and a long load: redis-py 8 gives up on
    a reply after 5 seconds and sends the command again.
  - **A page's lineage among its siblings reads the parent once:** with the board's scope, the
    statement that finds a page's lineage to its siblings named the parent in one MATCH and the
    page's entities in a second, and FalkorDB planned the two as a Cartesian Product that sought
    the parent again for every row. The parent is now bound once (`WITH p`). At 5 million
    entities, the page holding a table that 20,000 lineage relationships point at took 37 ms
    instead of 64, with the same answers on five domains; the rest is the walk over that table's
    relationships.
  - **Three 5M targets restated, and the misses agreed:** on the 5M key just written, the top
    level's first page took 13.7 ms (p50) against PS3's 10, a page at a cursor 10.5 against 10,
    and a 100,000-child container's page at a cursor 16.2 against 12. Loaded again from disk, the
    same key answered in 8.4, 5.5 and 11.5 ms. A check on that key found why: the helpers' first
    backfill adds four properties to every entity, and that alone slowed its reads (the
    100,000-child page from 11.8 to 25.8 ms) until FalkorDB loaded the key again. With the
    maintainer, those medians are now 16, 12 and 19 ms (the fresh numbers plus about 15%), and
    `docs/FALKORDB_DEPLOYMENT.md` advises one restart after a key's first backfill. Three reads
    stay short, agreed and left for the follow-ups `board_budgets.json` names: a page beside a
    table 20,818 lineage relationships point at (14 / 123 ms against 8 / 20), ancestor chains not
    yet cached (89 / 101 against 30 / 90), and a search by words, which takes seconds and, with
    4–8 sessions, holds FalkorDB's query threads.
  - **A child held twice is one child (R7.1):** two containment relationships between the same
    two entities — two containment types, two spellings of one, or parallel copies — drew the
    child twice on the board (at one spot, under one id, its other place left empty) and listed it
    twice in the navigator; where the server counted the relationships, a container showed a
    "+1 more" that no page could fill, or stopped loading pages before its last child. The
    containment index every canvas shares now holds each child once for each parent, by its first
    edge, and an entity that holds itself stays among its own children but is never placed by that
    edge, so it no longer counts as its own parent. Every child count FalkorDB reads live counts
    distinct children (`count(DISTINCT …)`), as the helpers already did, and so do the Postgres
    readers of a draft or a past version (an entity, a children page, the top level), a large
    draft read a page at a time through its head pointers included. With the
    preview off this fixes, on every canvas, on keys without helpers and in drafts: a container's
    count and its "+N more" over a child held twice, whether all its pages are loaded, and the
    entity drawer's count of loaded children; and an entity whose only containment is to itself
    is no longer read as its own parent. Distinct counts cost nothing measurable: on the kept
    731,822-entity key with every count live, each read the change touches (the top level, a
    300-child page, the page holding the 100k folder, that folder's pages, the batch, nodes by
    urn) took the same time before and after, within run-to-run noise.
  - **Opened no deeper than 64 levels below the focus (R7.2):** a chain of containers opened one
    inside another far enough (20,000 levels) overflowed the browser's stack ("Maximum call stack
    size exceeded") and broke the board and the navigator. The board now opens no container 64
    levels or more below the top, or below the container focused inside: one that deep is drawn
    closed, its pill offers to focus inside it (which opens it there), its menu offers "Focus
    inside to open", and Open level leaves it, and anything open inside it, alone. The navigator
    opens rows as deep below the focus as the board does, and focuses inside a row past that. A
    board under 64 levels is unchanged.
  - **Lines and cards over every open frame, however deep (R7.3):** React Flow stacks what a frame
    holds above the frame, so a frame stacks at its depth. A frame 21 or more levels below the focus
    stacked over the lineage lines (a line ran under its background), a pointed card in a frame 32
    or more levels down sank under it, and the zoomed-out overview went under frames from 41. Lines,
    cards, a pointed card and the overview now stack above the deepest frame the board opens (none
    64 levels down, R7.2), and the scale harness's geometry gate fails any frame stacked at or over
    the lines, or anything else under the cards.
  - **Containment loops on the board (R7.4):** an entity a loop brings back on the way down — a
    container inside something it holds, or an entity that holds itself — is drawn as a loop tile,
    "↻ Holds this", which goes to it. Before, it was left out while its container still counted it
    as shown, and the focus of a board focused inside a loop was drawn again inside itself. The
    navigator lists such an entity as a row that names where it is, and lists the focus at its top
    when the focus sits in a loop (it listed nothing). Going to an entity whose way down starts in a
    loop, or lies 64 or more levels below the focus, now focuses inside as far as it takes at once,
    where it waited two seconds and then focused inside the whole way.
  - **A trace or a reveal of very many (R7.5):** a trace whose board held more than about 150,000
    entities at its top, or a reveal answered with as many relationships, failed with "Maximum call
    stack size exceeded": each list was added in a single call. They are added one at a time.
  - **Deep nesting stays readable (R7.6):** an island whose header merges a chain of more than
    three levels names the first and the last, with "…" between them; pointing at the "…" lists the
    levels it hides. Before, each level took its own step and pushed the island's own name out of
    the header. The structure navigator stops indenting after eight levels: deeper rows keep the
    eighth level's indent and rails, and carry a level chip ("L12"). Before, a row 30 levels down
    began 426 px in.
  - **Three ways the board left entities out (found by R7.7's property tests):** a board focused
    inside an entity that holds itself drew that entity again at the top of its own board; it is
    now a loop tile there, as wherever else a loop brings an entity back. Two containers that hold
    each other, each recorded first as the other's parent, were drawn nowhere — nor anything under
    them — when other open containers held them too, and those showed tiles pointing at nothing;
    the loop is now drawn from where the board first reaches it. And a child two open containers
    hold was drawn in neither when the one it belongs to sits at the 64-level cap, drawn closed
    (R7.2), because the board also reaches it by a shorter way; it is now drawn in the other.
  - **The Tree's top grid makes room for summary cards (found by R7.7's property tests):** with
    nothing hanging below the top level, an open card that holds nothing is drawn as a summary
    card, wider than a closed one, and the grid spaced every card at a closed card's width, so it
    overlapped the card beside it. Each column is now as wide as the widest card.
  - **Containment ranges from level 2 pass no entity twice (R7.9):** where containment loops — two
    folders inside each other — a search for what lies two or more levels inside an entity, or
    above it, could go round the loop: with L1 and L2 inside each other and L3 in L1, "inside L1,
    from level 2" found L3, by L1 → L2 → L1 → L3. FalkorDB 4.20 and later follow a range by
    trails, which never take a relationship twice but may pass an entity again (4.18 could already
    end a route on an entity it had passed). Every engine now counts a route only when it passes no
    entity twice, as lineage ranges past one hop already did, and so does the reference the engines
    are held to; a new live test in CI's live job holds them to it over loops, diamonds and
    folders with two parents (45 of its 192 cases differed before). With the preview off this
    fixes saved searches, views and rules that ask for ancestors or descendants from level 2;
    ranges from level 1, and containment without loops, answer as before. The check makes those
    statements longer (the largest the test sends parses at 3,124 against 1,992, where the
    service allows 200,000) and its 192 cases about a tenth slower on its small key.
  - **The board's cards named for a screen reader (R8.2):** a screen reader met each card, island
    and section of the new Graph canvas as an unnamed "group". The board is now named "Graph
    board", and each card by its name as the card shows it (the business label in the Business
    view). Each is described by what it is and how it stands, as its type line, pill, marks and
    ports show it — "System, open, 6 applications, selected, 2 matches inside, edited in this
    draft, 3 flows in, 2 out" — and a staged rename reads true at once. A "+N more" tile, a deck,
    an alias or loop tile and a boundary chip are named by their buttons; a loading skeleton, and
    an open container that only passes its one child through, draw nothing to name and are
    hidden. Keyboard focus draws a ring around the card, kept in forced colours: about 3 px on
    screen however far out the board is zoomed, and with the card as it is zoomed in — 2 px at its
    thinnest, where the cards show in full, 3 px at 100%. The focused card rises above its
    neighbours as a pointed one does.
  - **The board from the keyboard (R8.2):** the board was a tab stop for every card it drew — up
    to 4,000 presses of Tab to get past it — and no key moved from one card to the next. It is now
    one stop, on the card last selected (or the first): Tab reaches it, then that card's own
    controls, then leaves the board. ↑ and ↓ step through the cards in reading order — through
    each open container before the card after it, and in Flow column by column — and Home and End
    go to the first and the last. Each selects the card it lands on (with Ctrl or ⌘, none), and
    while a key is held the selection waits until it is let go. → opens a closed container or
    steps into an open one; ← closes it, or steps out to what holds the card. Space adds the card
    to the selection or takes it out; Enter or Space on a "+N more" tile or a deck presses it.
    F2, Enter, F, C, Delete and T act on the card with focus as on one clicked (Delete and T on
    the whole selection when the card is part of it). A card off screen is panned on before it
    takes focus, and when the card with focus goes — closed, deleted, folded into a deck — focus
    moves to the card nearest it, never to the page. React Flow's own keys, and its spoken hint
    about selecting and moving nodes, are off on the board.
  - **A card's menu from the keyboard (R8.2):** Shift+F10 or the menu key opens the focused card's
    menu at the card, as a right-click there does. Focus goes to its first item; ↑ and ↓, Home and
    End move through it; Esc closes it and gives focus back to the card. The board's menu is read
    as a menu of items — a switch on an item's row as a checkbox — and an item that can't be chosen
    still takes focus, so its reason is read. Each button that opens a card's menu says so, and
    takes focus into the menu and back. "Search inside" joins a container's menu, so every tool a
    card shows when pointed at is in it. A right-click on a card now also puts focus in its menu.
  - **A card's tools for the keyboard too (R8.2):** the card holding keyboard focus shows the tools
    the pointer brings up — Focus inside, Search inside, Trace, Details, its grip and link handle
    in a draft — and they stay while Tab moves into them. An open container's link handle shows in
    its header, and a section's header tools show, the same way. A card a click focused shows
    them only under the pointer, as before.
  - **The board says what changed (R8.2):** a screen reader hears what each action did — "Finance
    opened, 8 inside", "Finance closed", "Showing 24 of 340 in Orders", where a go-to landed
    ("Now at Orders, in Sales"), where focusing inside or backing out left the board, the
    arrangement, a trace begun and left, and a selection of several ("3 selected"). Focus moves
    aren't said, since each card is read as it takes focus, and neither is what a notice or the
    trace's progress already says.
  - **Focus kept after an action (R8.2):** focus no longer falls to the page when an action
    redraws what had it. A card's pill keeps focus as the card opens into a frame and closes
    again; in Flow, opening hands it to the first card inside. Backing out from the crumbs puts
    it on the container left. An alias, loop or boundary tile, the selection trail, an overview
    block and a deck's pick move it to the card they lead to. A trace moves it to what was traced
    and, on leaving, back to the card it was on. A card that goes (deleted, closed, folded into a
    deck) passes it to what it holds, else its nearest neighbour. Focus in the navigator stays
    there, and once the reader moves focus off the board, nothing pulls it back.
  - **The board's keys from the navigator (R8.2):** the navigator no longer keeps the board's keys
    to itself. In its list, T traces, F opens the Lens on, F2 renames, C starts a link from, and
    Delete or Backspace deletes, the row the keys are on — selected first, as a card is — and `?`,
    `/`, Esc and ⌘0–3 do what they do on the board. The keys the list takes (the arrows, Home, End,
    Space, Enter) go no further. What a search found elsewhere in the graph is reached with ↓ too:
    landing on a hit warms its way up, Enter goes there, and the keys follow it to its row once it
    is loaded. The Structure and Types tabs each name a panel that is there. After a rename, from
    F2 or a card's menu, focus goes back where it was: the card, or the navigator's list.
  - **Decks, a table's columns, and a card's grip and link handle from the keyboard (R8.2):** a
    deck's list (Tree's stack of folded cards) is read as a list of its cards, named by its
    heading: from its find box or the list itself, ↑ and ↓ move through it, Enter shows the card in
    its row, and → or Shift+Enter shows it and opens it. A table's columns are read as a list,
    "Columns of accounts", each column named with its type and marks. → steps into it from the
    table's card, at the selected column or the first; ↑ and ↓, Home and End move and select (with
    Ctrl or ⌘, only move); Space adds a column to the selection; ← goes back to the card. F2, T,
    Delete and the other keys act on the column the list stands on. A click on a column now puts
    the keys there too — before, they stayed with the table's card, so F2 or Delete after clicking
    a column could act on the table. In a draft, Enter on a card's grip asks where to move it, and
    Enter on its link handle opens "Link to…"; a column's link handle is for the pointer only (C,
    or the menu's "Link to…", link from the keyboard). When "Move to another parent" or "Link to…"
    closes, focus goes back to the card, from the menu as from these keys.
  - **The card keys in the `?` sheet, names that say what they show, and focus kept as the drawer
    opens (R8.2):** the board's `?` sheet listed none of the keys for its cards. A new group, "On
    the board's cards", lists Tab, the arrows, Home and End, Space, Shift+F10 and a deck's keys,
    and in a draft the Edit group adds Enter on a card's grip (move it to another parent) and on
    its link handle ("Link to…"); the sheet scrolls in a short window. A card's pill, a "+N more"
    tile, the zoom percentage and a column showing its ID were named in other words than they
    show, so someone using voice control couldn't reach them by saying what they saw. Each is now
    named with what it shows — "Open Finance, 8 systems", "+28 more tables, Show more", "85% —
    zoom to 100%", "id, urn:col:orders.id, bigint". Where selecting opens the details drawer, ↓
    onto a card near the board's right edge lost focus to the board: the drawer narrowed the board
    and the card was no longer drawn. The board now pans that card back into view, and it keeps
    focus. Zooming back in no longer leaves outlines — keyboard focus, a change, a search match —
    as thick as they were zoomed out.
  - **The new Graph canvas falls over on its own, and says so (R8.3):** an error in the board used
    to reach the view's own boundary: "This view encountered an error", the raw message, and a
    Retry that brought the same error back; and the board's code, loaded once a deploy had
    replaced it, stayed broken until the page was reloaded. The board now has its own fallback,
    under the versioning bar and the restored-draft banner, which stay up. It says "The new Graph
    canvas ran into a problem", keeps the raw message behind Details (with Copy details), and
    offers **Reload the canvas**, which mounts it afresh, and **Open on the current Graph
    canvas**, which opens that view on the current canvas for the rest of the visit, with a notice
    over it and **Back to the new Graph canvas**. Anything staged in a draft is kept. The board's
    code is fetched again if it fails to arrive, then the page reloads once; if it still can't be
    downloaded, the fallback offers **Reload the page**. Each error is reported to telemetry as a
    new `client.error` event — where it broke, the error's name, its message with URNs, email
    addresses, ids and long numbers taken out, and the names of the components it broke in, at
    most three a page load — and Admin → Telemetry lists them under "Errors — what broke, and how
    often". Its "events total" still counts the docs and tour signals only.
  - **The new Graph canvas has its own guide page (R8.4):** "The New Graph Canvas (Preview)"
    (`/guide/graph-board`) says how to open it level by level, find and go to any entity, read its
    lineage, trace from it, arrange it and keep it, edit on it in a draft, use it from the keyboard,
    and what isn't there yet. The switch's "Learn more", the view page's help and the board's
    keyboard shortcuts lead to it. Five pages that said only a Context View traces with its dock,
    has the Lens or takes edits, or that a Graph view is "positioned freely", now say what holds
    with the preview on; the Context View's banners are listed for the new canvas too; and the API
    guide documents `PUT /views/{id}/arrangement`.
  - **What it takes for the new Graph canvas to leave preview (R8.5):** "New Graph Canvas: Release
    Criteria" (`docs/features/graph-board-release.md`, in the developer docs) sets out every target
    it was measured against, met, restated or missed, with each agreed miss's follow-up; the checks
    that gate a merge; the pilot, on a deployment of its own with the switch on; the four things
    that must hold before it is on by default in production; and how to take it back. The browser's
    five agreed misses join `frontend/scripts/graph-budgets.json` under `missed`, and
    `graph-scale.mjs` prints each as an agreed miss while it stays within the worst run agreed, and
    as MISSED past it. The release notes are `docs/RELEASE_NOTES_2026-12-10_graph-board-preview.md`.
  - **"Graph board at scale" catches regressions in its timings, and reports on every pull request
    (R8.6):** each timing in `frontend/scripts/graph-budgets.json` has a CI ceiling (`ci`): the
    larger of its target and the worst of 24 CI runs plus 25%, rounded up (first screen 2,710 ms,
    press to paint 380, the longest task 190, the lines at 100,000 loaded 114, a pan frame 84, Fit
    510; the rest at their targets). On CI, a run of every fixture fails past one; the targets still
    print as met or missed for the local run on the production build, which is the release bar. The
    workflow no longer filters pull requests by path: it looks at what the pull request changed,
    and passes at once, with a notice, when that is none of what the fixtures measure, so the check
    can be made required. The nightly churn is not held to the ceilings.
  - **Leaving a trace gives the board's camera back exactly, again (R8.7):** with the structure
    panel open, leaving a trace could leave the camera where the trace had it, at the trace's zoom
    and nudged up or down. The panel comes back as the trace goes, so the board's size changes,
    and the keeper of keyboard focus (R8.2) took that for the board narrowing beside the card with
    focus and moved the camera to it, cutting short the board's own move back. While the board
    moves its own camera, the keeper now reaches no card against it; it waits until the move has
    landed, and moves the camera only if the card still isn't drawn there. Found by the real-app
    walk; a test holds it.
  - **A pan away from a clicked card stays where it was put (R8.7):** clicking a card gives it
    keyboard focus, and the details drawer opening beside the board narrows it. The keeper of
    keyboard focus (R8.2) compared the board's size with its size when the card took focus, so once
    a later pan took the card off screen, it took the culling for the narrowing's and brought the
    camera back to the card: a reader couldn't pan away from a card they had clicked. It now brings
    a card back only when the board, as big as when the card was last in view, would still show it,
    and a narrowing that leaves the card in view resets that size. Found by the visual fixtures
    (`where:flow`); two tests hold it.
  - **A large draft on the new Graph canvas says what it holds at once (R9):** on a draft too
    large to list, the new canvas's Review & Save said "Nothing pending" until the draft's
    breakdown by type had been counted — up to a minute at 500,000 changes, or never if that count
    failed — so it offered neither the draft's saved list nor **Publish this draft…**, its button
    stayed disabled with nothing staged, and the change navigator offered no Unsaved / Saved /
    All. All three now go by the draft's total, known at once, as the Context View's do.
  - **A closed card on the new Graph canvas says how many saved changes it holds (R9):** on a
    draft, a closed card shows beside its pill how many of the changes saved on the draft sit
    inside it, at any depth, over a bar split new / edited / removed — the server's count, as the
    Context View's folded rows have shown it since #735. A click steps through those changes on the
    board, or opens the card where the draft is too large to list them. The board asks only about
    the closed cards it draws, so its asks follow what is drawn, never what is loaded. Zoomed out,
    where the count steps back with the pill's, the card says "Changed inside" on its edge; an edit
    staged inside a card, which the server's count doesn't hold, still says so beside it. The
    board's Display menu has the Context View's switch, "Count changes inside cards"; nothing is
    counted in a trace or at a past revision. And a canvas that closes while it is still asking
    asks no more: an answer that came late could put a closed view's counts in place of the next
    view's, on the Context View too.
  - **Go to any entity, however deep:** the drawer's Locate, the selection trail and "Show on
    canvas" reach an entity no page has loaded — thirty levels down, the 50,000th child of a
    container, a top-level entity past the first page, inside a containment cycle — in about a
    tenth of a second over a 40 ms link. Only its path is loaded (one store update: the entities on
    it, the containment between them and its lineage) and drawn: each container on the way keeps
    the step beside its window rather than widening to it, so going to the 50,000th child draws
    one card, not fifty thousand. Warming a search hit up loads its path without moving anything on
    the board, and the shared reveal of the other canvases no longer loops on a containment cycle.
  - **Search the whole graph from the board:** the toolbar's box is the Context View's — its top
    matches with each hit's path, `/` to type, ⌘⇧F for every result grouped by the type of the
    top-level entity it sits in, then by that entity — over the whole data source and as deep as
    the board drills (its searches ask for 64 levels, not the view's display depth; the current
    Graph canvas asks nothing and searches exactly as before).
    Matches are outlined and what holds none steps back; a closed container says how many it holds
    ("✦ 622"), an open one in its header; a "+N more" or a Tree deck says how many matches it hides
    and, asked, shows the container's own beside its window. **Search inside** any container from
    its header, its card's tools or its "+N more" ("Find in these"). Going to a hit draws its path
    alone, in about a fifth of a second however deep. The structure panel's find box is the same
    search: what is loaded filters the tree, and what the graph holds beyond it lists below
    ("Found elsewhere in the graph", each with its path), a click away on the board.
  - **Browse by type:** the structure panel's Types tab lists every entity type of the view with
    how many the graph holds; a type opens to its entities a page at a time from the server, with a
    find box over them, and a click goes there on the board. On the 5.3-million-entity harness:
    4.2 million tables counted, a page of them in 0.2 s, one found by name in under a second.
  - **Lighter with a thousand cards drawn:** cards off screen stay undrawn through every open,
    close and glide (the board gives each its size, so nothing is measured to find out), a
    container's children are sorted only while it is open and once per page, and the structure
    panel scrolls to a selection once rather than on every change. Over the scale harness's
    200-step churn (about 1,000 cards drawn, 11,000 loaded) the longest task per step fell from
    305 to 109 ms (p50; 604 to 332 ms p95) and a step settles a third sooner. `graph-scale.mjs`
    takes `--steps`, `--unminified`, `--profile=a-b` and `--trace=a-b` to show where a run's time
    goes.
  - **Lines that cost what is drawn, and hovers that cost no more than they show:** a container's
    "+N more" stands for everything it does not draw — one holder the board asks about, not each
    child behind it — so what the board asks and lays lines over grows with what is drawn, never
    with what is loaded (two "+N more" still meet); lines that come out the same are kept, so
    nothing redraws them. Lines dim and light at once rather than fading: a fade was an event per
    line, so with a thousand cards drawn every hover sent thousands. Cards gliding under a still
    pointer no longer light up as they pass. Over the scale churn's steps 100–200, click to next
    paint fell from 504 to 232 ms (p50; 1,232 to 464 ms p95).
  - **No frame lost to a line's dashes:** a dashed or dotted line — a roll-up, a link — carries
    at most 80 dashes: a longer one keeps its pattern, its dashes wider apart (as a long line,
    seen from far, reads anyway), and only a line short enough marches when lit. Chrome strokes,
    measures and rasterises a dashed line dash by dash, so one long dashed line across a big board
    could cost a second of a frame. The wide stroke a pointer finds a line by is no longer painted either (it
    was half of what the board painted). On the scale harness, opening a container with a
    thousand cards drawn that took 6 s (one 1.3 s frame) now takes 1 s, its longest task 78 ms;
    over the whole 200-step churn, click to next paint is 136 ms (p50; 224 ms p95, from 1,056)
    and the board's longest task 71 ms (124 ms p95, from 710).
    `graph-scale.mjs` reports the board's longest task apart from the harness's stand-in server,
    prints each long task's make-up under `--trace`, and takes `--css=` to try a rule's effect.
  - **Open level on a wide board:** a level too wide to open at once opens a checkpoint's worth
    at a time — about 2,000 entities, the containers nearest the view first — and asks, as All
    levels does: Load 2,000 more, Load everything, or Stop here. It never draws past 4,000 cards:
    there it stops and says so (focus inside a container to open more of it). On the scale
    harness, Open level over 800 top-level entities drew 4,620 cards and loaded 27,740 entities in
    one pass (3.5 s, one task of 840 ms); it now opens the nearest 20 in a second, and Load
    everything stops at 3,996 cards. The Context View's Open level is unchanged.
  - **Walked in the real app:** `node scripts/graph-live.mjs` sets up a workspace over the demo
    graph, its aggregation and a Graph view through the API, switches the preview on and walks the
    board in Chromium as a reader would — three levels opened, Islands, Flow and Tree, a search and
    its hit, the Types tab, Focus inside and back, a card dragged and the page reloaded, the view's
    default saved and cleared, Business and Technical — failing on a console error, a failed
    request, an overlap or a step that does not land. Its first runs found one fault, fixed: for
    three seconds after you went to an entity, the camera kept going back to it as the board
    settled, so a Fit, a zoom or a drag in that time was undone. Now the camera follows it only
    until you do something. Likewise, the board frames itself once more when its lineage first
    lands only if you have not touched it yet: a press or a key before then (a chevron, the zoom
    pill, "+N more") keeps the camera where you put it, instead of zooming out to fit everything.
  - **Trace on the board:** press **T** on what is selected (up to 25 entities), Shift +
    double-click a card or a column, or use a card's **Trace** hover tool, the menu's **Trace
    Lineage** or the drawer's **Root Cause**, **Impact** and **Full Lineage**. The board becomes the
    trace, drawn in Flow with a column per hop: what you traced in the middle ("Focus"), what feeds
    it to the left ("1 up", "2 up"…), what it feeds to the right. Each card wears its part — what
    you traced in the accent, upstream and downstream in the lineage's colours, the containers the
    flow only passes through stepped back — and says how much inside it is on the lineage ("4 on
    this lineage"); entities the board never loaded are drawn from the trace. Opening a card, Show
    more and the depth (Trace settings) change only the trace: nothing is asked for again within
    what was walked. From the press of T the board is read-only — nothing is edited, moved or
    arranged, and Focus inside, search inside and the layout switch wait — and the menu adds to the
    trace, removes from it or traces from a card. **Esc** (once a popover over the board has closed)
    or **Exit trace** gives the board back exactly as it was: what was open, the selection, the
    camera. A trace never writes what the board has loaded; a test holds the board to that.
  - **The trace's dock and history on the board:** while a trace is open, the trace dock sits at
    the foot of the board, as in the Context View — what was traced and how far it reaches, the
    sides and depth read, its starting points (each can be taken out), **Share** (a link that
    opens the trace as it is, open cards and all) and **Export and save** (CSV, JSON, or kept in
    this browser, saying what changed since when it is opened again). Each trace of a view is kept
    in its history with its depth and what was open: the dock's back and forward go through them,
    and the list under **Trace** picks one up again, beside the traces you kept. A link with a
    trace opens it as the view opens, once; leaving it frames the board. The zoom and the map rise
    above the dock. None of it writes what the board has loaded.
  - **The Focus Lens on the board:** **F** opens the Focus Lens on the one entity selected, as the
    toolbar's Lens does, and a card's menu opens it too (**Focus Connections**). Its **Trace**
    traces, on the board, from what you picked in it. Its **Show on canvas** draws the path you
    walked in it on the board — up to the last 24 entities walked to, each one's way opened as going
    to it opens it — then frames them together and selects where the walk ended; what could not be
    drawn is said. While a trace holds the board, the Lens offers no Show on canvas: drawing would
    load into the trace. The harness's screenshots (`trace`, `trace:dark`), the scale run (a whole
    domain traced, within the board's 4,000 cards) and the real-app walk ("Trace a column, then
    leave") each trace, then leave, and check that the board comes back as it was.
  - **Safe to edit in a draft, with Review & Save on the board:** in a draft you may write (with
    editing on), **N** and the command palette's **Create** (⌘⇧P, now on the board) open the
    hierarchy builder in the board's right rail, and what it makes appears inside its parent at
    once, beside the parent's window. The tool row's **Review & Save** opens over the board, with
    **Undo** and **Redo** (⌘Z, ⇧⌘Z); saving keeps the board as it was — what was open stays open,
    the selection and the drawer stay on the same entities under their saved ids — and asks for its
    lineage again. Stepping through the changes (from Review & Save or the version bar) goes to each
    on the board, and the drawer's **Choose a new parent…** works here. What the draft changed wears
    the canvases' colours on cards, columns, islands and sections — new in green, edited in orange,
    deleted in rose and struck through (with what it holds), dashed until saved, solid once saved
    on the draft — and a closed container, a "+N more" or a table's hidden columns holding a change
    say **Changed inside**. A relationship drawn in the draft reads new; one deleted in it leaves the
    board, even where a roll-up counted it. On Published, and while a trace holds the board, none of
    it is offered and the editing keys do nothing — from the very press of T. What a draft made is
    never asked of the server: opening it shows what was made inside it ("Nothing inside" else), and
    its lineage, a trace, the Lens and a search inside wait until it is saved, and say so; a view's
    default arrangement never names it.
  - **Editing from the board's menus and keys:** in a draft you may write, a card's menu leads with
    **Rename** (or F2) — the name edited in place, over the name itself, the business label in the
    Business view — and offers **Add Child Entity**, **Duplicate…**, **Link to…**, **Move to another
    parent…**, **Delete from data** and **Ask about this**; a selection of several adds **Compare &
    edit N…**. ⌘D copies an entity with everything inside it, and Duplicate… chooses what comes
    with the copy: the copy appears beside the original, with **Undo**. The Delete key and Delete
    from data stage the delete as one step, with a notice that offers **Undo** and **Review &
    Save**. A right-click on the empty board offers **Create Entity Here** ("Add inside …" when the
    board is focused inside a container) and **Select All**; on a line, **Edit Edge** opens what it
    stands for, and a line that is one relationship can also be reversed or deleted. A selection
    gets the selection bar (Compare & edit, Trace, the Lens for one, Details where a click does not
    open them), and the drawers' **Locate all** shows every entity on the board. On Published and in
    a trace the menus read, and offer none of it. Duplicate… no longer asks the server about what a
    draft made, on any canvas.
  - **Moving an entity by its grip:** in a draft you may write, a card's hover tools — and an open
    container's header — carry a grip. Drag an entity by it onto another and it moves inside it: a
    change to the data, staged for Review & Save, with a notice that offers **Undo**. A chip under
    the pointer says what a drop there would do ("Move inside Billing · changes the data", "Move to
    the top level · changes the data") or why it can't (a type that can't hold it, a type that
    needs a parent, a container deleted in this draft), and where it would land wears a ring. The
    empty board is the top level — or the container the board is focused inside; a "+N more" or a
    deck stands for its container. **Esc** puts it down, the board pans near its edge, and the
    click a drop makes selects nothing. A plain drag of a card still only arranges the view. None
    of it on Published, in a trace, or for what the draft deletes.
  - **Drawing links on the board:** in a draft you may write, a pointed card — and a table's column,
    an island's or a section's header — carries a link handle on its right edge. Drag from it onto
    another card, column or header: when one relationship type fits, the two are linked at once,
    with a notice that names the link ("Linked Orders → Billing · Feeds") and offers **Undo**; when
    several fit, a picker asks which. While a link is in hand the pointer aims, lines are seen
    through, and the card under it says whether a drop there would link. **C** turns the Connect
    tool on (click a card, then what it links to), or, with one entity selected, links from it;
    the menu's **Connect To…** does the same, and the reminder at the board's top can find the
    target by name instead. **Esc** steps back. Several at once: a selection dragged onto a card
    (or a card onto a selection) asks how to link them, and the selection bar's **Link…** links the
    selection to entities picked on the board. Every link is staged for Review & Save. The tool
    row's **Properties** opens the Property Manager, and search results can be edited in bulk —
    every match, or what was picked. None of it on Published or in a trace, and a trace begun
    mid-link puts the link down.
  - **Editing on the board, checked in a browser:** the graph harness can open a draft on its view
    (`draft=1`), and four of its screenshots edit in one: `edit` (and `edit:dark`) — systems
    renamed, added and deleted, two changes already saved on the draft, and a closed domain that
    changed inside, each marked; `grip` — a system held over another domain by its grip, the chip
    saying what the drop would do; `connect` — a link drawn onto another system, and the picker
    asking which type; `review` — Review & Save over the board. The real-app walk
    (`node scripts/graph-live.mjs`) turns version control on for its data source, then edits in a
    draft: a rename, a new dataset moved into another container by its grip, a link, Review & Save,
    a reload into the draft — all of it still there — and the draft discarded.
  - **A line no longer takes the press meant for a header it crosses:** lines are drawn over open
    islands' and sections' headers, and a line passing over one — often a line from a card near
    the island's edge, curving back to the top level — took the press meant for its close pill or
    tools, and opened the line's details instead. Where a line crosses a header or a button on the
    board, it now yields: the press reaches what lies beneath.
  - **A card renamed on the board stays in view:** a container shows its children in order by
    name, the first dozen with "+N more" for the rest, so a new name could move a card past them
    and out of sight the moment it was renamed. A card renamed with F2 or the menu's Rename now
    stays drawn, at its new place in the order. After a reload it takes its place like any other
    card, and the "+N more" holding it says that something inside changed.
  - **Display rules on the board:** the view's display rules paint the board as they paint the
    Context View. A card, island or section a rule matches takes the rule's tint and frame (solid
    or dashed), and a table's columns take theirs row by row, alongside a row's selection and
    search marks. The rule's chips name it: in a card's facts line, as dots on its type line where
    there is no room for one, and on an open island's header. A relationship a rule matches is
    drawn in the rule's colour, width and dash, and is never dimmed. A change mark outranks a
    rule's tint and frame; in a trace, lines take no rule's look. The Property Manager's counts now
    resolve on a Graph view (they stayed at "Counting…"). The graph harness shows all of it with
    `rules=1`.
  - **The board's Display menu:** it now offers what the board draws to, from the Context View's
    own controls: density, entity icons, line weight and lineage colours, and in the Technical view
    line motion, frosted cards and arrow markers. A Reset puts back what the menu shows (the
    Business view doesn't offer it for the Technical view's settings). The board follows each
    switch, where before it ignored them: without the type badge a card keeps its type's dot and
    drops the word; without icons, cards, islands, sections and a table's columns show no glyph;
    frosted cards let lines show through, without the blur the Context View's cards use, since the
    board can draw 4,000 of them. The toolbar's Lineage switch now hides and shows the board's
    lineage, as the legend does, and the canvas tour's lineage step finds it. These settings are
    shared with the other canvases, as before; the Graph and Hierarchy canvases' menus are
    unchanged.
  - **The board's status, where the Context View keeps it:** the top of the board is now the
    Context View's status stack, and its banners show on the board in the same words, pushing the
    board down rather than covering it. They say when:
    - connections are still catching up;
    - summaries are missing;
    - a read hit its cap;
    - the graph store refused part of a read under its per-query limits, with a link to adjust
      them for system administrators;
    - the store is failing over;
    - what is shown is the last known good copy;
    - a rebuild is under way;
    - relationships failed to load, with Retry;
    - no containment types are configured;
    - a subset view can't list its matches.

    The provider's pill now sits in the stack instead of over the toolbar's search. The connect
    pill and the selection trail share one lane under it, the pills first, so neither covers the
    trail. Bottom right, one column above the trace dock holds the tab's memory, what this view has
    loaded, and the map; the selection bar keeps clear of it. The memory shows when the tab is
    heavy, or always with the Display menu's new "Show memory usage". The view badge no longer
    floats over the board on layered-lineage views.
  - **The board's empty states, keys and shortcuts:** the board says it is empty only once the
    view's load has come back with nothing, never under the overlay of a load that failed or is
    still warming. A blank (hand-built) model opens on the Context View's "Start building", which
    opens a draft; in its draft it offers "Add your first entity", with its first steps in the
    bottom-right column. On the board:
    - ⌘0 (Ctrl+0 elsewhere) fits the board, as the zoom pill's Fit and the Display menu's Fit now
      do alike, never closer than 110%; ⌘1–3 zoom to 50%, 75% and 100%;
    - Esc closes the drawer (the entity's or the relationship's), then puts the search away, after
      a trace and after any dialog open over the board;
    - ⌘I opens and folds the trace's dock;
    - `?` lists the board's keys (its edit keys only where it takes edits), with a way to the app's
      Help, which `?` opens everywhere else. A keyboard button beside the zoom opens the same list.
  - **The search's Show only and Hide on the board:** the search token's segments now apply to the
    board, as they do in the Context View. Show only draws the matches and what holds them; Hide
    draws all but the matches. The selection, and each entity gone to while the filter stands,
    stay drawn. A container's "+N more" (a table's footer, a Tree deck) says how many the search
    left out, apart from what Show more can bring; one standing only for what was left out offers
    nothing to show. The top of the board is filtered too, behind its own tile. Lines from what
    is left out end on that tile, as for a window: a filter hides cards, never flows. Hide offers no
    "✦ N matches" on its tiles, and only Highlight steps the board back around the matches.
  - **Filter columns on a table's card:** "Filter columns…", in an open table's hover tools and in
    its menu, puts a box in place of its name. A moment after the last key the rows narrow to the
    columns whose name, as the view shows it, holds what was typed. While the table has columns no
    page has brought, the server is asked for its matches among them (up to 100), which are listed
    with the rest. The footer counts them ("6 of 150 match", with a "+" while more may match on the
    server) and offers Show more past the window; with none, a row says "No columns match". Enter
    or a click away keeps the filter, as a chip on the card's type line; Esc or its × clears it. A
    filter lasts while the board is open, is never saved, and narrows the board, never a trace.
    Lines from the columns it leaves out end on the footer.
  - **The Technical view's extras on the board:** with IDs shown, a table's columns show their
    identifiers, as the Context View's rows do — on a line below the name, each row taller by it, or
    beside the name at minimal density. A card's hover tools offer More, which opens its menu, as
    the Graph canvas's toolbar does. The Business view has neither.
  - **The rest of the board's chrome, checked in a browser:** eight more of the graph harness's
    screenshots — `rules` (and `rules:dark`): display rules' tints, frames and chips on cards and
    columns, and a relationship rule's lines; `status`: a banner over the board, the connect pill
    and the selection trail in the stack, and the memory gauge, Data loads and the map down the
    dock; `empty`: a blank model's "Start building", and `empty:failed`: no word of empty over a
    load that failed; `filter`: a table's columns narrowed, matches from the server among them;
    `isolate`: Show only, at the top and inside; `shortcuts`: `?`, Esc and ⌘0. The real-app walk
    puts a display rule on its view and finds its tint and chip on SILVER's datasets, then filters
    a dataset's columns, shows only what a search matches, fits the board with ⌘0 and opens the
    list of keys.
  - **The structure keeps its names while a draft opens:** the board reads a draft's graph afresh,
    and for a moment the structure's rows showed each entity's identifier and a stand-in icon in
    place of its name and its type's look. Each row now keeps the name and look it was listed with
    until the list follows the board.
  - **A trace has the camera from the press of T:** the board frames itself once more a moment
    after its lineage first lands. A trace begun in that moment no longer gets that frame, neither
    over its own framing while it runs nor over the camera it gives back on the way out.
  - **The structure no longer holds on to every board it has shown:** each handler it kept between
    renders held the render it was made in — the loaded graph as it stood then, and the handlers
    kept in that render, back to the first. A long session kept every past copy of what the board
    had loaded: after the scale harness's 300 random steps, 446 MB. Its handlers are now made once
    and call the latest: the same steps hold 116 MB, the board's own share 99 MB. The scale
    harness reports the board's heap apart from its stand-in server's and fails past a budget.
  - **The board no longer holds on to every board it has drawn:** the structure's fault, in the
    board itself. Each function the board kept from one render to the next held the render it was
    made in, and the functions kept in that render, back to the first: after the scale harness's 300
    random steps, 43 MB of past boards. Its handlers, and the actions its cards call, are now made
    once and call the latest; the functions it reads while drawing are made from just what they read.
    The same steps now hold 65 MB, the board's own share 48 MB (116 and 99 before); the scale
    harness's budget for it falls from 124 to 60 MB.
  - **An entity two open containers hold is drawn once:** each drew a card of its own — the same
    entity twice, each container making room for it. It is now drawn in the container the board
    first found it in, when that one shows it (the one Go to, the selection trail and the filters
    follow, so opening another never moves it), else in the first open one in reading order; an
    entity at the top of the board stays there. Every other open container shows a card in its
    place, "Shown in Billing ›": pointing at it lights the entity, and a click goes there. A table
    lists such a column as before. Flow, which draws no containers, draws the entity once, with its
    path.
  - **The board draws no more than it has room for:** 4,000 cards held only for Open level and the
    trace; opening a container whose open containers were remembered, Show more, Load more at the
    top, a restored board, a go-to and Focus inside could each draw past it. Room now goes to the
    top of the board first, then to open containers in the order they were opened. One opened past
    it draws what fits and a tile saying so — "Showing 3 of 30 · The board is full · Focus inside" —
    and nothing already drawn moves to make way; closing something gives its room to the next in
    line. Show more and Load more ask for room first, and say "The board is full — focus inside, or
    close something" when there is none; top-level entities past it are counted on the top's tile,
    which then opens the search. A restored board loads only what it has room to draw, and a go-to
    draws its step beside a full container's cards. The scale harness fills the board and fails
    past 4,600 cards (the budget, plus what was asked for by name and the tiles), or when a page
    landing takes room from another container.
  - **Open level after a pause:** paused at a checkpoint it stayed greyed out, and nothing offered
    to go on. It can now start afresh, and a container's menu offers what the pause does — Load
    2,000 more, Load everything, Stop here — as the Context View's does.
  - **The map costs nothing while the camera moves:** React Flow's map drew a shape for every card
    and checked every card on each camera frame. The board's map now draws the board's own boxes —
    one shape per colour, the open containers faint under the cards — redrawn only when the board
    changes, and a moment after the board itself; its view frame follows the camera without
    redrawing anything. A drag on it pans the board, the wheel zooms, and a click goes there (to a
    card, the card).
  - **Panning keeps the pointer:** dragging the bare board, each card sliding under the pointer was
    hit-tested and pointed at, frame after frame. The pointer is now the board's until it lets go.
  - **Lines follow the camera without searching the page:** the lines, the Tree's branches, Flow's
    headers and the overview are drawn in the board's viewport through React Flow's portal, which
    looked its place up on every change — each camera frame among them — through every drawn
    card's markup. The board's portal looks it up once.
  - **What is closed costs nothing:** a deck re-read every loaded name whenever a page landed, and
    the command palette and Link to… worked through every loaded entity while closed. A deck now
    reads names only while its list is open, and the palette and Link to… exist only while open.
    With the changes above, over the scale harness's 300 random steps a press paints in 248 ms and
    its longest task takes 112 ms (p95; 296 and 164 before), and a drag across 4,000 drawn cards
    misses fewer frames (p95 67 ms, about 100 before).
  - **Glides render nothing per frame:** each frame of a glide — after an open, a landing, a switch
    of arrangement — rendered the board again, React Flow over every card, and the lines. React Flow
    now has each change's final places at once; one clock outside React draws the moved cards on
    their way there (moving each card's frame, and sizing a card that grows or shrinks) and bends the
    lines and the Tree's branches that meet them, frame by frame, and nothing renders until it is
    over. A card taken in hand ends a glide; one that comes into view mid-glide joins it where it is.
  - **A page costs what it brings, however much is loaded:** each page that landed cost what the
    board held, not what it brought — the store copied its lists, the node and containment indexes
    were built again whole (each child list included), and the board found its top level again
    among everything loaded, sorted and counted it, and split every loaded relationship into lineage
    and links. The indexes now follow the store from one version to the next, grown by what each
    page adds (any other change still builds them whole), and the board asks only what a page
    touched: its top level keeps its order with what landed put in place, and the top's count and
    the lines' split follow each landing. At 100,000 loaded, a page of 100 costs 0.8 ms in the
    store and its indexes (38–86 ms before, over two runs) and 13 ms for the board's visible tree
    (18–31 ms before).
  - **The navigator follows landings too:** the structure navigator found its top level again among
    everything loaded on every landing and sorted it, and put in order the children of every
    container it listed, open or closed. It now asks a closed container only whether it holds any,
    keeps an open one's order until its children or their names change, and follows its top level
    from one landing to the next, as the board does; the board's list of its top level (for the
    links between them) and the edge of a focus inside follow landings the same way. At 100,000
    loaded, the navigator's share of an open falls from 42–55 ms to 24 ms at most. And a
    container's kept order no longer keeps alive the version of the store it was sorted in, as
    R5.7's sort cache did for each container opened and closed since.
  - **The lineage read is of what is drawn:** each page's rows had their lineage to the rest of the
    board read once the page landed — every row of every page, drawn or not: of a page of 100 whose
    window draws 12, all 100, and of a page a hover warmed, all of it. At 100,000 loaded, the lineage
    of 100,000 rows nobody saw, each read competing with the pages for the browser's connections.
    The board now reads the lineage of the rows it draws, as it draws them: a page whose window draws
    12 reads 12, and Show more reads the next ones as they appear; a page a hover warms reads none
    until it is opened, and a hover warms a closed card only while the board has room to draw it.
    Every other canvas reads every row, as before. At 100,000 loaded, loading what the board does
    not draw reads the lineage of none of it, and a page of 100 reads that of the 12 it draws.
  - **Search counts what the board shows:** once a search finished, the match counts its answer
    left out were read for every loaded container — on every page that landed, a walk through
    everything loaded, and a count asked for each container in it, drawn or not. The board now asks
    for the containers it draws or tests: the top level and the children of every open container
    (those behind a "+N more" too — Show only tests them all), each once, and a container's children
    when it opens. Every other canvas asks as before. Search also asks the data source whether it can
    search, rather than which kind it is.
  - **The navigator lists an entity two open containers hold once:** the structure navigator listed
    such an entity under each of them — and, opened, everything below it, twice: rows with one key,
    which React may drop or double as the list changes, and which the keys could not tell apart. It
    is now listed once, with what it holds: where the board draws it (on the path of a focus inside),
    or, in a search or where the board draws it nowhere, where the list first comes to it. In each
    other container a row says where it is — "payments-hub-events · in Payments Hub ›" — and Enter or
    a click goes to its row and selects it on the board.
  - **The board at scale, checked in a browser:** five more of the graph harness's screenshots —
    `alias` (and `alias:dark`): an application two systems hold, drawn once and as "Shown in …" in the
    other system, in Islands and Tree, once in Flow, and listed once in the navigator; `pause`: Open
    level stopped at its checkpoint of 2,000, Open level still to hand, and Load 2,000 more opening
    the rest; `map` (and `map:dark`): the board's own map, its frame following the camera and a click
    on a card there going to it. The harness's estate takes `shared=1`, under which each system after
    a domain's first also holds the first application of the one before it. The real-stack walk opens
    the board two levels with Open level.
  - **Tracing on the board, the groundwork:** the pieces the board draws a trace with, each tested
    on its own — the trace's frame (one lane, each chain under its highest walked ancestor; a card's
    count and its "+N more" only ever about its children on the lineage; the 200 top-level entities
    nearest the focus, the rest behind a "+N more"; past 4,000 cards the deepest open containers
    close first, never one that holds a traced entity), each card's column by the Lens's hop rule
    (upstream left of the focus, downstream right), and the trace's lines drawn between the cards
    and rows their ends land on. The graph harness traces too: its stand-in server answers the trace
    walk as the server does, page by page. A trace's telemetry now says which canvas traced
    (`surface`).
- **Playground** (`playgroundEnabled`): your own workspace at its first stage — one shared sandbox
  anyone who can sign in may join, on its own sandbox provider, with a per-person graph quota.
  - **Three ways to start:** a sample (a retail pipeline, a customer 360, an ML feature pipeline),
    a file, or a blank graph — each a versioned data source, as in any workspace.
  - **Your own data sources, on approved semantic layers or your own:** a file (the simple
    things/connections CSV or JSON, or the standard import file — CSV, TSV, ndjson, JSON or Excel)
    becomes a data source on the organization's approved semantic layer that best fits it, or on
    one of your own. Types are matched to the layer's before anything is made; the data source is
    created, then the file loads through the standard import (progress, refused rows with why,
    retry into the same data source). **Add more data** opens Import on it, in a draft.
  - **Semantic layers of your own:** start one blank, by copying one you can use, from a layer file
    exported from Semantic Layers, or from a file's types; edit it in the Semantic Layers editor
    and publish versions yourself, whatever the org's editing switches say; share it with the
    Playground, read-only for others. Moving a graph into a workspace takes its layer along — it
    becomes that workspace's — and an org editor can **Approve for everyone**.
  - **Samples that teach:** a Context View, a Graph view and a Hierarchy; saved searches and a
    display rule; a described data source; and an example change waiting for review.
  - **Makers finish their own work:** on graphs they made they publish drafts, merge reviews (a
    draft's, or a fork's into their graph), revert, restore, pause and resume editing, sync, and
    update their forks from the parent, all without the publish permission. Nobody gets that
    permission in the Playground: others' graphs are read-only to them, and drafts start private.
  - **Guidance:** a "Your first steps" checklist ticked from what you did, a Playground chip on
    its views, a tour, and a guide with a learning path.
  - **Graduate:** move an experiment into a workspace you run, or bring it in a workspace request —
    views, saved searches, drafts, reviews, details and contacts go with it.
- **Workspace requests** (`workspaceRequestsEnabled`): a wizard to ask for a workspace — its purpose,
  teammates, groups linked to the identity provider, the Playground graphs to bring, the data it
  needs — that Org and Super Admins approve, send back or decline; reminders after 3 days,
  escalation after 7.
- **Workspace groups** on a workspace's People tab, with links to identity-provider groups that a
  platform administrator confirms (a queue under Workspaces → Requests), suggestions and a preview
  of who would get access.
- **Data requests** (`dataRequestsEnabled`): ask for data to be connected to a workspace; workspace
  admins, the platform team and the source's named Owner or Stewards connect it, never the person
  who asked. Reminders and escalation by urgency.
- **Questions and conversations** (`conversationsEnabled`): ask a view's owners and its data's
  contacts about it, openly or privately, about one node or the whole view; @mentions, accepted
  answers, watching, Inbox notices, question marks on the canvas, question counts on cards, people's
  profiles with your own conversations, reminders after 3 days and escalation after 7.
  A question about one node names it by its name, after the things it sits in, with its ID; hovering
  it shows its type, its whole path and its whole ID.
- **Data source details** (`dataSourceMetadataEnabled`): a description, links and tags; sensitivity
  and Certified / In review / Deprecated status, set by the source's named Owner and Stewards or
  workspace admins, shown on the source, its card and every view built on it; how it was onboarded;
  an Activity tab members can read; a Sources filter.
- **Analytics → Collaboration**: questions asked and answered, time to a first reply and to an
  accepted answer, the most discussed views and data sources, and the questions waiting longest;
  on the Data tab, how well sources are described and how requests are answered.
- **Guided tours**, a persona-aware Dashboard and command-palette actions for the new flows.
- **Every relationship property in a view, exactly**: `POST /search/catalog` with
  `subject: "relationships"` lists the properties of the relationships between the view's items. It
  reads every one, not a sample. For each relationship type it gives:
  - how many carry each key, and the kinds its values are stored as;
  - its exact range and its values;
  - how many hold it in the relationship's JSON.

  It has the item catalog's shape, follows a draft's changes, and never reads roll-ups. In CI it
  completes over about a million relationships, with one item holding half of them, in about a
  minute, with no statement over two seconds.
- **Make a relationship property a field**: from a relationship's properties, a property its
  relationships already carry becomes a defined field of the relationship types you choose. The
  platform's own keys (`id`, `confidence`, `properties`, `gvHash`) are refused, and built-in types
  take no fields.
- **Compare and edit several relationships of every kind**: hierarchy links and associations, as
  well as lineage (roll-ups stay read-only). A field the type keeps unique is never given one value
  for several. Adding a property suggests the names others of their types carry. The Property
  Manager offers "Compare the N selected relationships".
- **Relationship properties in the Property Manager**: the Properties tab switches between
  Entities and Relationships. A relationship property gets what an entity property has:
  - how many carry it, its kinds, its values and their counts, in each relationship type's colour;
  - how many hold it in the relationship's JSON;
  - "Find relationships with / without this", and the same from a value or a type;
  - set, rename, copy, remove, normalize, map values, convert and "Make it a field…" from its row.

  The bulk dialog reads relationship keys and every value from the catalog. It falls back to a
  sample only where no catalog can be read.
- **Display rules for relationships**: a rule can apply to relationships — a Connections search,
  its ends optional, through the types you pick, with an edge filter by any operator — and draws
  their lines on the Graph canvas in its colour, dashed or dotted, thin or bold, with its chip.
  The editor asks what a rule applies to, then its condition (with a count of what it matches),
  then its look, shown as it will be drawn. A bundled line is styled when any relationship it
  stands for matches; a roll-up never is. The Context View's lines take them too, the chips on the
  selected card's lines and in a hovered line's card. Library files carry them, warning of
  relationship types the view's semantic layer doesn't have. Advanced Search's "Make a rule" makes
  one from a Connections search, or a saved one in the library. On a draft, a rule's look and
  count are the draft's — for the relationships it changed and for those at the items it changed.
  A draft's count reads the published relationships only at items it moves into or out of a rule's
  From or To, and what an item costs is bounded by the cap however many relationships it holds. A
  later commit is folded in: the count reads only the relationships and items that commit wrote,
  unless it deleted something, changed the hierarchy, renamed an item or wrote more than half the
  draft (then the draft is read whole). Existing rules are unchanged.

### Changed

- **FalkorDB 4.22.6 everywhere:** Docker Compose, the test stack, Helm, the image the Kubernetes
  overlays build (from 4.20.6), the topologies, CI and the start-up scripts move from 4.18.11 to
  4.22.6, and a test holds them all to one version. Before 4.22.3, FalkorDB lost an index's entries
  of 0 whenever it built the index again from disk (a restart, a failover, a replica's full sync),
  so a lookup through the index missed those entities until each was written again: the board's
  top level, `level`, and aggregated lineage's level and depth pairs. Under a burst of writes to
  one graph, 4.22.6 refuses each write past about 1,024 queued ("Write queue is full") and stays
  up; the backend now answers that reply as busy (429, retried), as it does a full query queue. A
  query's time limit starts once it holds the graph's lock, not while it waits for it. A path of
  several hops never takes a relationship twice: search answers as before, except that through a
  containment cycle a search for what lies two or more levels down (or up) can find one more
  entity, and an ancestor chain through such a cycle now goes round it once and on to the top,
  where 4.18 stopped inside it. Dependabot no longer offers FalkorDB 5 or later: the 6.x line still
  loses the zeros.
- **Traces over large lineage build faster**, in the Context View and on the new Graph canvas. A
  trace's lines now count the hops only for the pairs of cards they join, instead of for every pair
  of containers the walk passed through, and working out what to open first no longer builds lines
  it then throws away.
  Measured on the new Graph canvas, a trace of a whole domain (4,500 entities downstream) takes
  3.3 s instead of 4.4 s, with its longest pause 205 ms instead of 277 ms; what it draws is
  unchanged.
- **Turning a switch on in Admin → Features turns on what it needs** (`depends_on`) in the same save,
  and says so. The Playground needs Version control and Build lineage from scratch.
- **Import takes the simple files too:** every workspace's Import accepts things/connections CSV
  or JSON beside the standard import file, says what it found before anything is sent, and names
  types the data source's semantic layer lacks. One standard, two ways in.
- **Every semantic layer records who made, changed, published and deleted it**, and each layer
  tells the reader what they may do with it (`access`); the editor follows it.
- **Playground members can see the organization's published, organization-wide semantic layers**
  — their types and fields, not anyone's data — to build on them. Layers kept to one workspace
  and system layers stay hidden.
- The Explorer keeps a selection to its list; the Review Center reads one workspace or all.
- **A relationship's properties are stored and searched as an item's are**: natively, within the
  same property-name budget as items (one count over both, since the graph store numbers them in
  one map and never frees a name), and the rest as values in the relationship's JSON. An edge
  filter now takes every operator (greater than, contains, between, …) on a relationship's own
  property. A property still held in the JSON is matched by is set, is, is not and is one of, and
  the search builder offers just those for it.
- **A relationship's drawer does what an item's does**: a relationship drawn or reversed in a draft
  can be given properties before it is saved, and reversing one keeps its properties and
  confidence; every kind of relationship but a roll-up has editable properties, typed from its
  type's fields with suggested names and values; a relationship deleted in a draft can be restored
  from its drawer or its History.
- **Restoring a deleted item brings back its relationships too**, with their properties and ids, as
  Discard in Review does. It is now one change to the draft, made at once, rather than a staged
  re-create.
- **A relationship can be watched as an item can**: Watch in the relationship drawer; a publish
  that changes it says so in the Inbox, and the digest lists it by its ends and type.
- **The import template and record schema know a relationship's fields**: an edge row's
  `prop.<field>` columns are typed from its relationship type, and the template shows an example
  for each.
- **Bulk clean-ups reach relationships**: replace, normalize, map values and convert, previewed on
  the relationships' own values. A job over a Connections search covers the relationships the
  draft added or changed, and lists those that no longer match.
- **A versioned graph's health shows its property names**: how many it uses of the graph store's
  65,534, the budget past which new names are kept as values (still shown and exported), a warning
  near and at it, and which keys on items and on relationships were kept as values.

### Fixed

- **The Graph canvas opens what you click.** A card's chevron (and its load-more button) took a
  press that moved a pixel for a drag of the card, so the click never arrived; a card whose child
  count the server didn't give now offers its chevron when its type holds others.
- **Zooming the Graph canvas no longer opens or closes entities.** Level of detail by zoom is off
  until the Technical view's LOD switch turns it on; it re-laid out the whole board under the
  reader.
- **An expand's children are never drawn stacked at one spot or lost.** A layout asked for while
  another ran came back unpositioned, and a layout that finished late drew the older set over the
  newer one.
- **A saved entity stays inside its parent on the Graph canvas** after a draft save rewrites the
  graph, instead of appearing on its own at the top level.
- **Links drawn or moved between Graph canvas cards are kept.** They went straight onto the canvas
  and were never saved; they are now staged for Review & Save, and only offered where the canvas
  takes edits.
- **Trace and the focus lens work on a source whose node identity is mapped** (to `id` or any
  other property, set on the data source, provider, workspace or platform). Entities the
  aggregation's identity stamp had not reached yet — no `urn` — were shown on the canvas but were
  invisible to the trace: an edge into one failed the whole page with a 500 (`GraphEdge targetUrn:
  Input should be a valid string`), and an unstamped focus or partner could not be loaded. Every
  query a trace makes now reads identity as the canvas does (`urn`, else the mapped property), as
  an index seek, and a source that uses `urn` runs exactly the queries it did. An entity with no
  identity at all is left out, once per trace, with a server warning naming it, never a 500. The
  mapped property's index is now created on the first index sweep, and the coarse first paint
  reads the roll-ups where they live in a dedicated projection.
- **The canvas reads a source whose node identity is mapped the same way.** Expanding a container
  with its sibling lineage — which the Context View does for every container — and reading the
  relationships from, to or around an entity failed with a 500 when one end had not been stamped
  yet, an unstamped container listed no children, and lineage into an unstamped entity was
  missing. Container pages (single and batched), relationship reads, the relationship drawer, the
  classic trace's expansion, the container lines drawn before a source's first aggregation run and
  an export of its relationships now read identity as above, and a source that uses `urn` runs
  exactly the queries it did.
- **The rest of the app reads a source whose node identity is mapped the same way, too.** The
  Graph and Hierarchy canvases' trace (finding its anchor, inheriting a container's lineage) and
  its drill-down; showing a search hit or jumping to an entity (its ancestors, its parent);
  browsing top-level entities, a layer's entities or an entity's descendants, where a page could
  stop at an unstamped entity; the container lines drawn once a source is aggregated; checking
  which entities a view's export or import holds, which reported an unstamped one as absent; and
  editing a relationship, whose reply said the edit failed when it had not. A source that uses
  `urn` runs exactly the queries it did, and a test now fails if a new graph read keys on `urn`
  directly.
- **Search finds every entity of a source whose node identity is mapped.** An entity the
  identity stamp had not reached was in no search answer: no hit, count, catalog figure or
  export row; a display rule never highlighted it; a name, a "within" or "inside" condition
  could not name it; a Connections search left out its relationships. Every search reads the
  mapped identity now, a page resumes on it, and a search kept from before a mapping changed is
  not reused under it. A source that uses `urn` runs exactly the searches it did.
- **Writing to an entity held by its mapped identity lands on it, never beside it.** A
  relationship drawn to an entity the identity stamp had not reached, or a saved graph naming
  one, created a second copy of it, or silently drew nothing while reporting success. The
  entities a write addresses are stamped first, and the write then lands on them. Copies made
  before this fix are merged into their originals by
  `backend/scripts/merge_identity_duplicates.py --data-source-id <ds>`: a dry run lists them,
  and `--apply` moves each copy's relationships onto its original and removes the copy (an
  identity two entities hold is left alone).
- **The classic trace's drill-down to a level, and its level-0 anchor, work on the graph store.**
  Both read their containment walk in a form FalkorDB 4.18 rejects as soon as the walk finds
  something: drilling a pair to a level answered with nothing ("descendants failed") on every
  source, and a level-0 trace always fell back from its root anchor.
- **The classic trace and its drill-down find their starting entities by type.** They looked
  them up without one, which reads every entity in the graph: on 200,000 entities a drill to a
  level took 47 ms (129 ms on a mapped identity) and now takes 2 ms; a column's trace took
  48 ms (83 ms) and now takes 16 ms (19 ms).
- **One entity the data source cannot answer no longer stops, or falsely fails, the rest of a
  trace.** The walk sends the entries it still owes up to 500 at a time; one that failed stopped
  that whole direction, and Try again re-sent the same batch. A failed batch now narrows to the
  entity that fails it and the rest load. "Part of the lineage could not be loaded" counts the
  steps that failed, not the ones still to load, the trace dock no longer says it while a trace is
  simply still loading, and whether a trace lost something no longer depends on which of its two
  first requests arrived last.
- **The property catalog never loses rows past one reply from the graph store**, which cuts a
  reply at 10,000 rows without saying so. Keys come back as one row, values kept as raw text are
  read in pages, statements about keys ask about 500 at a time, and the tag-set cutoff fits inside a
  reply. A wide or raw-heavy view could otherwise count some properties short.
- **A graph whose projection is catching up answers 501 for every catalog request**, as the route
  intends, rather than a 500 when one key's every value was asked for.
- **A relationship property held both natively and in the relationship's JSON reads the same
  everywhere**: the JSON's value, as the relationship drawer shows it. Search results and exports
  showed the native one.
- **Relationship discovery samples each relationship type on its own**, so one type with millions
  of relationships (containment, roll-ups) no longer leaves others unseen.
- **Enabling version control keeps every property of a graph another tool built.** A
  relationship's own properties (`r.weight`, `r.\`my prop\``) were not copied into history — only
  the platform's `r.properties` bag was — so they disappeared the first time the graph was rebuilt
  from history, and the canvas never showed them. They are now read, copied, checked and served:
  - the enable re-reads a sample of connections from the source, every property, and counts every
    property of every item and connection it copied (`edge_sample_matches`, `properties_kept`);
  - an item's own property under a name the platform keeps for itself (`entityId`, `properties`,
    an `entityType` its label doesn't say) is kept as `__src.<name>`, and an item whose name or
    description is a number is copied instead of left out;
  - an integer relationship id, a text `confidence` and a `properties` that isn't JSON no longer
    fail the enable; date and time values are stored the one way dates are.
- **Nothing the source holds is dropped without a person deciding.** A connection held more than
  once — the same source, type and target, under one id or several — loses nothing when its copies
  agree (read twice under one id they fold; under ids of their own they stay, as before); when
  they differ, the enable pauses before anything goes live and lists them, with
  their versions side by side: keep the first, merge them (every property, the value picked where
  they disagree), leave versions or properties out, per connection or for all — or fix the source
  and re-check it. Values JSON can't hold (NaN, ±Infinity, a NUL character) pause it the same way,
  to be stored as text. Connections that shared an id with another are given one of their own.
- **Reversing a relationship onto one of the same type already there the other way** is refused at
  once, with the message drawing one gives, instead of only when the draft is saved.
- **An export re-imports every property as it was**, into the same graph or a new one: a value a
  cell can't give back (a blank, padding, a `\N`, text that reads as a list, a control
  character) travels in `properties_json`.
- **Bring into history** copies every property the way the enable does; a value history can't
  hold is refused as such (422), not reported as an unavailable graph.
- **Paging the top level, or a layer's entities, reads every entity once.** Each page after the
  first went on from the last name shown, and the graph store (FalkorDB 4.18) answered "the names
  after this one" from its index of names, wrongly: a page could start again before the last name
  shown, repeat names and leave others out. Paging 16 entities three at a time reached 7 of them,
  and paging them backwards never ended. Each page now compares the names it has read, which the
  index does not answer for, so every canvas reads each entity once, in order.

### Removed

- **`POST /api/v1/{ws_id}/graph/trace`**, which has answered `410 Gone` since its deprecation
  window closed on 25 May 2026. It now answers `404`; trace with `POST …/graph/trace/closure`
  or `POST …/graph/trace/v2`.
- **The legacy lineage reads behind it** — `get_upstream`, `get_downstream`, `get_full_lineage`
  and `get_trace_lineage` on every graph provider, `ContextEngine.get_lineage` — and the
  frontend's `getUpstream`, `getDownstream`, `getFullLineage` and `useLineage`, which only ever
  called that route. Also the unused GraphQL sketch in `backend/app/graphql`.

### Upgrading

- **FalkorDB 4.22.6 is one way.** It loads what 4.18 and 4.20 wrote, but they can't load what it
  writes: take a backup first, move the data through the RDB (never an AOF incremental), and
  upgrade replicas before their master. Its first start builds every index again from the data,
  zeros included. `docs/FALKORDB_DEPLOYMENT.md` (§5c, *Upgrading to 4.22.6*) has the steps, and a
  check to run first on a graph another tool writes.
- **Roll back only to a release that holds #720.** That release leaves the new Graph canvas's
  stored helpers and their stamp alone, and marks the stamp stale before it writes a graph the
  platform owns; when this release comes back, its readers count live until the helpers are written
  whole again. A release without it holds back the changes of each graph the platform owns and
  rebuilds the graph in place, its reads on Postgres meanwhile. "New Graph Canvas: Release
  Criteria" (`docs/features/graph-board-release.md`) has the release order, the UAT shakedown that
  comes before the merge, and the way back.
- **Migrations** `20261120_1000_playground` through `20261126_1000_disc_analytics`, joined with
  main's line by `20261127_1000_merge_bulk_recipes` and `20261128_1000_merge_reusable` (nothing to
  run). They add the Playground role
  (`workspace_playground_member`), the requests, groups, contacts and conversations tables, and
  nullable columns on existing tables.
- **`20261124_1100_aal_ds_type` builds an index on the activity ledger** (`auth_audit_log`), with a
  bounded lock wait. On a large ledger, run the upgrade off-peak.
- **`20261129_1000_ontology_owner`** adds `ontologies.owner_workspace_id` (a key to `workspaces`,
  cleared when it goes) and `owner_visibility`; existing layers are the organization's, as before.
  **`20261129_1100_oal_imported`** lets a semantic layer's audit log record `imported` — every
  import that changed a layer used to fail on that check (Postgres; databases built from the
  models already have it).
- **A row ceiling for imports:** `IMPORT_MAX_ROWS` (0, no limit, by default) is now enforced; the
  Playground has its own, **rows per import** (200,000), next to its graph and semantic-layer
  quotas (5 and 20) in its settings.
- **`20260727_1400_invite_tokenver` was edited** to check for its column with the inspector instead
  of Postgres-only `IF [NOT] EXISTS`; databases that ran it are unaffected.
- All five new switches ship **off**. Turn them on under Admin → Features; set up the Playground
  (its sandbox provider) before turning it on.
- **`20261202_1000_bootstrap_review`** adds `graphver.bootstrap_review`, what an enable holds for a
  review (created by the versioning worker where alembic doesn't reach the graphver schema).
- **`20261203_1000_gv_ps_prop_names`** adds `projection_state.property_names`, the reading each
  update records (created by the versioning worker where alembic doesn't reach the graphver
  schema). Until a graph's next update, its health shows its data source's last statistics count.
- **`20261203_1100_watch_edges`** adds `graph_watches.entity_kind` (`node` by default).
- **Existing relationships keep their properties in their JSON** until they are written again, and
  read and search as before meanwhile. The next full rebuild of a graph rewrites each relationship
  once into the new form; nothing has to be run.
- **Graphs enabled before this release** may lack their relationships' own properties in history.
  **Check sync** now reports them as differing; **Bring into history** copies whatever the graph
  still holds. A graph already rebuilt from history no longer holds them.

### Known limitations

- There is no email or chat delivery: notices are in the Inbox only.
- Starting a sample is covered by tests against stand-ins for the graph store, not a live
  FalkorDB; a data source from a file loads through the standard import, whose live tests run in
  CI.
- Excel files go to the server as they are, so the Playground can't rank semantic layers against
  them or match their types beforehand; their rows are still checked against the layer.
- Analytics charts overflow their cards at phone width (as the Content tab already did).
- An item's labels after its first, and a relationship type of the source's own named
  `AGGREGATED`, are still not copied by an enable.
- A CSV or TSV export carries numbers and booleans as text (NDJSON, JSON and Excel keep them), and
  no flat file carries a property whose value is null.
- A bulk job over a Connections search doesn't reach a relationship the draft didn't change whose
  ends it changed to match; the job's summary says so.
- On a draft, a relationship display rule whose From or To follows relationships, tests the view's
  layers or names an item the draft changes keeps the published look and count for what the draft
  changed, and a rule's count is the published graph's once the relationships and items the draft
  changed, with the published relationships at items it moves, pass
  `GRAPHVER_DRAFT_SEARCH_MAX_DELTA` (200,000); each says so.
  A view with more members than can be listed can't evaluate them.
- One relationship per source, type and target, as before (both directions and several types per
  pair are supported). Several of one type between two items is proposed as an opt-in per type in
  `docs/versioning/20-parallel-relationships.md`.
- A connection kept or merged by a review is one connection in history; the source graph keeps
  every copy until it is rebuilt from history.
- On the new Graph canvas, a "+N more" counts one fewer for each entity a draft made in a container
  whose children are not all loaded (the server's count does not hold them yet), and an entity a
  save gives its real id may glide once to its place among its siblings.
- On the new Graph canvas, as on the Context View, display rules paint only what has been loaded:
  an entity a trace brings in that the board never loaded shows no rule's look in the trace.

---

## [Unreleased] — Traces you can hand on, take away and keep, and views of a quarter of a million members

A trace of twenty selected tables could be read in the dock and nothing else: no link (a link
carried one entity), no file, no view, no way to keep it. And a view of a search's sources and
consumers stopped at 5,000 entries. Now a combined trace shares, exports, becomes a view and is kept
in the browser with what it found; anything large — the complete trace, a search's matches with
their lineage, a view of up to 250,000 members — is worked out on the server a step at a time, on
versioned and unversioned graphs alike.

**Full detail:** `docs/RELEASE_NOTES_2026-11-18_trace-share-export-views.md`.

### Added

- **Share a combined trace.** The link carries every seed (up to 25); one-entity links are
  unchanged. A link too long to open leaves the open cards out and says so.
- **Export & save on the trace dock:** CSV and JSON of what the trace shows; **Everything it
  reaches…**, the complete trace from the server, with its flows on request; **Save as view…**;
  **Save trace**.
- **Saved traces**, kept in this browser per user and view with a compressed copy of their results:
  re-export without a walk, reopen against live data and see what changed since.
- **Member sets** (`POST /{ws}/graph/member-sets`, `…/members`, `…/download`): a membership spec
  resolved completely, resumably and shared, up to `MEMBER_SET_MAX_MEMBERS` (1,000,000), streamed
  as CSV, NDJSON or JSON.
- **Advanced Search → Export → With their sources & consumers…**, uncapped.
- **`POST /{ws}/graph/view-members`**: a list view's members, one layer a page at a time.
- **Search inside a list view of more than 5,000 members** reads its members in bands from
  `view_members` instead of refusing (FalkorDB).
- **A view that follows another** (`layout.kind: "follow"`): a list view that is a subset of the
  view it follows, served that view's layers live and placed as it places them, with members people
  move or Always include kept on top; searched by its layers; **Waiting to update** when the view
  it follows changes how it places things. **Save as view…** on a trace chooses it.
- **Where each entity sits, in every export**: `parentUrn`, `parentName`, `parentType`, `path`
  and `pathUrns` in the dock's CSV and JSON, saved traces and member-set downloads.
- **List views' members nest in their containers** (`inLayer` on the member feed).

### Changed

- **List views hold up to `LIVE_VIEW_MAX_MEMBERS` (250,000) members**, counted alone (containers no
  longer count), kept in a `view_members` table instead of the view's layout. Making, previewing and
  refreshing a large one answer 202 / `running` with progress until it is worked out; the canvas
  pages each layer instead of loading every member.
- Narrow's resolver asks each closure step for 10,000 nodes rather than 2,000, and keeps a node's
  shortest distance when it is found again nearer.
- The base view's **Subsets** list shows when either `searchViewsEnabled` or
  `viewMembershipEnabled` is on, and lists views that follow it.

### Fixed

- **Preview and Save as view answered 422 (`extra_forbidden` on `waitMs`)** against a server
  older than the browser. The browser no longer sends `waitMs`; a cross-tier fixture pins every
  request body it builds.
- Saving a view from inside a subset view no longer fails with "This view has no layers to copy".

### Upgrading

- Migrations `20261118_1000_member_sets` and `20261118_1100_view_members`. The second moves list
  views' members out of their layouts and marks each to be worked out again on its next open.

### Known limitations

- Neo4j and Spanner have no closure walk: member sets answer 501 there.
- The canvas's own Narrow still starts from a search's first 5,000 matches; a view saved from it
  starts from every match. A layer lists 5,000 members on the canvas.
- Saved traces stay in one browser; member sets are not on the API-key surface yet.
- A view that follows another re-places its members on its next open after the view it follows
  changes how it places things, and can't have members moved in it on a draft yet.

---

## [Unreleased] — Automation that leaves an audit trail, and never blocks people

Integrations that change a versioned graph often left history hard to read: every commit looked
like a person's, and none said which key or request made it. They also blocked people: every
commit put every open draft "behind", so a connector syncing every few minutes meant nobody could
publish without pulling first. Now every commit says who made it and how, every change to a
published graph is in the activity log, and people publish past automation that didn't touch their
work. This is phase 1 of [change streams](docs/versioning/19-change-streams.md); phase 2 lands an
integration's many small changes as a few commits.

### Added

- **Read modes: what a graph's readers get while a new version lands.** A system administrator
  chooses for the platform, and workspace administrators for a workspace or a graph within the
  modes the platform allows (Admin → Versioned graphs, a workspace's **Versioned graphs** tab, a
  graph's settings; below):
  - **Always the latest** (the default, as reads have always worked): the newest published version
    at once, read from Postgres until FalkorDB holds it.
  - **Keep serving, update in place**: the version FalkorDB last finished, at full speed, while the
    next is written into the same key, paced; readers may see part of it before the rest.
  - **Keep serving, switch when ready**: exactly that version, while a large change is built in a
    second key, checked, then switched to in one step. The key is a copy of the serving one when its
    node has room, else it is seeded from Postgres on the node with most room, the serving key's
    lineage summaries carried over (**How a build makes its key**: auto, copy only, or seed from
    Postgres). While it runs, a copy holds the new key and its own buffer, each about the graph's
    size (**Room a copy needs**, ×2.2 by default); a seed holds about the graph once. A copy's or a
    seed's room is reserved on its node while it is written, so builds and
    loads never take the same room, and every step resumes after a restart. It needs a key the
    platform owns and **New-version builds** on (Admin → Features).

  The watermark, the sync chip and the admin inventory say which mode applies, where it was set, and
  while a build is under way, its step ("Showing #5 · building #6"). Each change is recorded in the
  activity log, with the settings' other changes (below).
- **New-version builds settings.** A system administrator sets, live, under Admin → Versioned
  graphs → Settings (Updates & loading, New-version builds and Database reads), how the projector
  paces its writes (the longest write statement, the target each aims at, the pause after each,
  and a longer one while reads wait) and the limits on reads from Postgres (a statement limit, and
  reads at once per graph and per process), with the room and lifecycle values the coming builds of
  a graph's next version in a second key will use. Each value shows the one in force, where it came
  from and its default; a value the server refuses is named, with why (`422 invalid_settings`). The
  builds themselves are behind **New-version builds** (Admin → Features, experimental, off).
- **Rebuilds and moves built beside the key that serves, for graphs read Keep serving, switch when
  ready.** With **Rebuilds and moves too** on (a New-version builds setting, on by default, which
  nothing read until now), an operator's rebuild, a rebuild the projector starts on its own and an
  administrator's move of such a graph are built in a new key seeded from Postgres, while readers
  keep exactly the version they have, then switched to in one step:
  - **A rebuild** seeds the newest version and carries over what it can of the lineage summaries,
    which the batch job then rebuilds. The rebuild's answer says so (`beside`), and Data health
    follows it to its switch.
  - **A move** seeds its new key on its new provider at the version served, its summaries carried
    over exactly, and nothing retires until the switch. The same move again answers with its build,
    and a move back to where the graph is cancels it (recorded as
    `platform.versioning.projection_move_cancelled`). A rebuild the move carried goes on, and a key
    the cancelled move went back to keeps retiring as it was.
  - A build that cannot finish, and a graph where it does not apply (another read mode, the setting
    or New-version builds off, a customer's key, a graph that serves no version yet, a move from a
    key part way through a change), is rebuilt or moved in place exactly as before. So is a rebuild
    the projector starts on its own when there is no room for its seed: it never waits. The admin
    inventory says what each build is for ("Rebuilding beside", "Moving to `<key>`").
  - The poll takes builds for at most half the graphs it takes, and a build backing off only once
    its backoff has passed, so builds waiting for room or a slot never hold up graphs that lag.
  - **Keep the previous copy for** (`updates.retireGraceSecs`) is at least 11 minutes. A data source
    versioned within the last 10 minutes may still read its own key, which must outlive that.
- **Admin → Versioned graphs: every versioned graph, and every setting they read, in one place.**
  The settings were spread over Admin → Infrastructure, a workspace's page and a data source's
  Versioning tab, each with its own way of saving. Now:
  - **Overview** says where things stand in a sentence, counts the graphs (in memory, unloaded,
    loading or waiting for room, building a new version, failing, with settings of their own), and
    lists **Every versioned graph**, moved here from Admin → Infrastructure. Each row says what its
    readers get and its class, opens its settings (**Settings…**), and has a menu: **Rebuild…**,
    **Check sync**, **Load now**, **Move…**, **Adopt…**, **Open data source**. **Reseed a
    provider…** sits above the list.
  - **Settings** holds every platform setting in seven categories: Reads & consistency, Updates &
    loading, New-version builds, Memory & residency, Database reads, Drafts & history and Imports.
    Each shows the value in force and where it came from (Default → Platform → Workspace → Graph),
    why it differs from the one chosen, what it means, what raising or lowering it changes, when to
    change it, and what we recommend. Search them with **/**, or show only those changed.
  - **One way to save**, everywhere: a change is staged; **Review changes** shows each value before
    and after, what it does to your graphs and any warning to acknowledge, and asks why; **Save**
    saves it, and **Undo** puts it back.
  - **History** lists every change: who made it, when, why, and each value from and to. **Put
    back…** undoes one.
- **A graph's settings, beside where it is worked on.** **Settings…** on its row in Admin →
  Versioned graphs, and **Open settings** on its data source's Versioning tab, open a drawer with
  each setting a graph can have, its value in force and why, and the same review and save. The
  Versioning tab's **Settings** card shows what readers get, the residency class, what imports
  match by, the replace guard and the draft levels, each with where it came from; it replaces the
  tab's drafts and imports settings. A fork's settings are its root's, and say so.
- **A workspace's Versioned graphs tab**: **Defaults** for the workspace's graphs, within the
  platform's limits; **Graphs**, what each graph sets itself; **History**, for workspace admins.
  The drafts and reviews policy moved here from the workspace's page.
- **Settings for the platform, a workspace or a graph, within the platform's limits.** Each value
  resolves graph → workspace → platform → the deployment's environment → the built-in default, and
  a fork follows its root. System administrators set the platform's, and may limit what workspace
  administrators choose: the allowed choices, a range, or a lock. A value a system administrator
  sets outside them stays in force, marked as an exception, so tightening a limit never changes a
  graph unseen. The settings that spend the graph store's memory or the database's capacity stay
  system administrators', at every level. Seven environment variables became settings an
  administrator sets live: how far behind a copy may serve, when idle drafts close, forks per
  graph, the trash window, the replace guard, the refused rows an import may skip, and matching
  properties per graph.
  - The settings API: `GET`, `PATCH /api/v1/admin/versioning/settings` (the platform's),
    `/api/v1/{ws}/versioning/settings` (a workspace's) and `…/versioning/graphs/{gid}/settings` (a
    graph's), each with `/preview`, `/history` and a revert, and the registry at
    `GET /api/v1/settings/versioned-graphs/schema`. A save is all or nothing, each value checked
    against the version read (409 `settings_conflict`); refused values are named
    (422 `invalid_settings`, 403 `setting_not_permitted`); a fork answers 409 `follows_root`.
  - Each save is one activity event: `platform.versioning.settings_updated`,
    `workspace.versioning.settings_updated` or `workspace.versioning.graph_settings_updated`.
  - `docs/RBAC.md` has who may set what, where.
- **The review rules are settings too.** **Approvals a review needs** (everyone asked, or a set
  number) and **Open threads hold the merge** sit under Drafts & history with the rest of the drafts
  and reviews policy: for a workspace or a graph as before, and now for the whole platform, where a
  system administrator can also lock either one.
- **Profiles: starting points for one outcome.** Balanced, Fastest reads, Always exact, Least
  memory and Big import tonight each set the settings they cover. Applying one stages its values at
  the level you are editing, only those you may set there, and says which it left out and why;
  nothing is saved until you review and save.
- **Set up with a guide.** A few plain questions, then the usual review: what matters most (the
  profiles, offered by their goals, each showing what it would stage), what people see while new
  data loads, whether graphs stay in memory, and who approves and publishes drafts, how long closed
  drafts keep their changes and the replace guard. It stages through the page, so the save bar
  counts what it stages and nothing is saved before the review; it never turns a feature switch,
  which saves at once. Closed with choices staged, it keeps them for **Continue setup**, or puts
  back what was staged before. A save ends on what was saved, how many graphs behave differently
  and where, with **Undo** for ten seconds. It is on the Settings page, the Overview and an empty
  History for system administrators, and on a workspace's **Versioned graphs** tab for its
  administrators; a first visit in the Business view points at it once. Each profile's goal comes
  from the settings registry, and the generated guide lists it.
- **Signals: what actually happened.** The settings' **Something's wrong?** finder counts, over the
  last day, the builds that waited for room, copies that timed out, builds dropped, reads asked to
  retry or served from the database while a graph caught up, graphs unloaded because memory ran
  short, loads that waited for room, replaces the guard stopped or stopped early, idle drafts closed
  and closed drafts' changes removed, each beside the problem it answers and the settings behind
  it.
- **Docs: [Versioned Graph Settings](/guide/versioned-graph-settings)**, every setting explained
  once: its facts, what it means, what it changes, when to change it, what we recommend, an
  example and the measured evidence, with the profiles, the signals, a glossary, what the
  deployment sets and a map of the old endpoints. It is generated from the settings registry in the
  code, which also writes the app's catalogue, and CI fails when either is out of date. The
  versioning chapters now link to it rather than restate a setting.
- **Replaces keyed by your own id handle the rows that don't carry it.** A source that keys rows by
  its own id (`identifier=prop.MY_UNIQUE_ID`) often has rows without it, such as a top-level
  container. It also meets graphs first loaded by urn (or made in the app), whose nodes never had
  the property. Those rows were refused (`no_key`, `two_entities`, and `end_refused` on their
  edges), and a full replace held with `rows_refused`.
  - **`identifier=prop.<name>,urn`: the property, then the urn.** A row with the property is found
    by it, and a row without it by its urn, as `identifier=urn` finds it. A row whose value no node
    holds yet is found by its urn too, and that node takes the value, so the next import finds it
    by the property. Edge ends work the same way (`source.<name>`, else `sourceUrn`). Every id is
    kept.
  - **Where to set it.** Available on `POST …/imports`, an upload's `complete`, the dry run,
    `…/identities/resolve`, a graph's default identifier, the reference connector
    (`--identifier`), and the import dialog ("Rows without it: find them by their urn").
  - **`replaceScope=keyed` deletes only what holds the property.** It applies to replaces with a
    property identifier: the nodes holding it, and the edges whose two ends both hold it. Nodes
    made in the app or by another source are left alone, with their edges, except an edge to a node
    the replace deletes, which goes with that node. It is on `POST …/imports`, an upload's
    `complete`, the connector (`--replace-scope keyed`), and the import dialog ("Delete only items
    that have this property").
  - **Refused rows say the one change that fixes them.** A held replace by a property alone counts
    the rows `prop.<name>,urn` would find by their urn (`summary.refused.hints.by_urn`): rows without
    the property, and rows whose urn is an item's that has none yet. Its message says to send it,
    and the import dialog offers **Find them by their urn**. An edge refused because its end's own
    row was refused says so, naming that row (`end_refused`). `summary.refused.byKind` counts node
    and edge rows.

- **Every commit records how it was made:**
  - `actorKind`: a person, a service account or the platform;
  - `apiKeyId`: the API key it came through;
  - `correlationId`: the request it came from.

  A job keeps its request's provenance, so an import or publish a key queued is attributed to that
  key, though a worker writes it.
- **Every change to a published graph writes an activity event**, under its data source, with the
  commit, its kind and counts, and who made it, through which key:
  - `workspace.versioning.published`, `main_edited`, `ingested`, `synced`, `reverted` and
    `restored`;
  - written only once the commit has landed, and a failure to record never fails it.
- **History tells people from automation.**
  - An Everyone / People / Automation filter (commit log `origin=people|automation`).
  - Chips name the service account, the platform or the API key behind each commit.
  - A run of one automation's commits on a day collapses into one row that opens to its commits:
    "Snowflake sync · 42 commits · 1,240 changes · 09:00–11:30".
  - The commit log names each key (`apiKeyNames`).
- **A publish credits each entity to whoever edited it.** Each version on the published graph names
  its editor. The commit still names the publisher, and its contributors everyone who edited.
- **A resumable import upload takes parts of the client's own size.** `POST …/imports/uploads`
  takes `partBytes`, from 5 MiB to 100 MiB; without it, parts stay 16 MiB. A multi-gigabyte file
  goes up in fewer requests (10 GiB is 103 parts of 100 MiB, not 640), and a client that already
  splits files its own way only has to say how.
- **An import's file can come in one request, up to 10 GiB** (NDJSON, CSV and TSV; JSON and Excel
  stay at 100 MB).
  - Sent whole to an upload's part 0 (`PUT …/imports/uploads/{id}/parts/0`), it is cut into the
    upload's parts as it arrives; the answer's `lastPart` says how far it went. Cut off, it keeps
    every part it brought whole: send the rest of the file to the first part missing. A body that
    ends off a part's end, or runs past the file, is refused and none of it is kept.
  - `POST …/imports` takes a file of up to 10 GiB as its body, where it took 100 MB. It resumes
    nothing; a chunked body is counted, and refused (`413`) as soon as it passes the limit.
  - **Or as the body that starts an upload**: `POST …/imports/uploads?fileName=…&format=…` with
    the file's contents as the body, in place of its name and size. Any type but JSON is the file
    (`application/octet-stream`, `text/csv`…), sent with its `Content-Length` or streamed without
    one. It is stored as the upload's parts as it arrives, one chunk held at a time, and answers
    `201` with every part `received`; complete it as any upload. The upload exists once the whole
    body is in: one that breaks off leaves none. A JSON body there is still the upload's
    description.
  - Measured with a 4 GiB NDJSON file sent whole: stored as its 257 parts in about 20 s with the
    API process's memory up 1–2 MiB, and every record read back equal to the original.
- **An import's file is checked against the digest its client sends.** `POST …/imports`, the body
  that starts an upload and `PUT …/parts/{n}` take a `Content-Digest` header (RFC 9530):
  `sha-256=:<base64>:` or `sha-512=:…:`, of that request's body. It is checked as the body
  arrives; one that doesn't match is refused (`422`) once it is in, and none of it is kept or
  imported (a part sent again with the right bytes takes its place; an import's job is failed
  unqueued, and the same `idempotencyKey` takes it back). A header that can't be read, or names
  only other algorithms, is `400` before any of the body is read. Without the header, nothing
  changes.
- **An import says which rows it refused, where they are in the file, why, and what to do — and
  can go on without them.** A replace with a few bad rows failed with "Nothing was deleted: 10 row(s)
  of the file couldn't be applied", naming neither the rows nor why, and nothing could turn the hold
  off.
  - Every import's `summary.refused` counts its refused rows for each reason (`byCode`). It names
    the first 20, each with where it is in the file (`at`: the line in NDJSON, CSV or TSV, the
    sheet and row in Excel, the item in a JSON array), its kind, label, code and reason. It says
    what to do about each reason (`fixes`).
  - It is built a window at a time as the import runs, so it costs nothing at any size and counts
    every row once across a resume.
  - A held import's message names the reasons, the first rows and the fix.
  - `GET …/imports/{jobId}/preview?refused=true` lists every refused row in file order, a page at a
    time (`after`, `nextAfter`).
  - An edge refused for a missing end now says which end, by what key: "its target
    urn:svc:ledger_v2 names no node the graph holds or the file makes".
  - `maxRefusedRows` on `POST …/imports` and an upload's `complete` lets an import go on without
    its refused rows: a count (`100`), a share of the file's rows (`0.5%`), or `-1` for any.
    Within it, a replace deletes what the file leaves out but keeps what a refused row still names,
    and `autoPublish` publishes, noting `publish.refusedRows`.
  - `0`, the default, holds as before. `IMPORT_MAX_REFUSED_ROWS` (Helm
    `config.imports.maxRefusedRows`) sets the platform's default.
  - The import dialog shows the refused rows grouped by reason, each reason with its fix. You can
    filter by reason, load every refused row on demand, and download them as CSV to fix in a
    spreadsheet. A replace held for its rows offers **Import the rest anyway**.
  - The reference connector takes `--max-refused-rows`.
- **Docs: Send Data From Your Service**, a new page for developers whose service sends data in. It
  explains how the flow fits together, with a diagram and the words it uses. It walks a first
  import in three requests, then upsert or full replace and the three ways to send a file. It
  gives the whole flow in curl, Python, Node.js, Go and Java (each run as written against the API),
  plus large files, resuming, and the common mistakes with their fixes. The Import & Export API page
  keeps the export → edit → import round trip, and opens with which page to read for what.
- **Reconcile imports in memory** (Admin → Features, `importInMemoryReconcile`, off by default). An
  import compares its file with the graph a batch at a time before it stages anything: a row that
  changes nothing is staged slim, already resolved, so a full snapshot sent again writes about what
  changed. The file is read twice, nodes then edges. Imports into an empty graph, and into types
  matched by team keys, run as before; an import keeps the way it started.
  - A snapshot of 200,000 rows sent again with 1% changed: 42–47 s instead of 72–76 s, 60 MB of
    staged rows instead of 330 MB, 206 MB of WAL instead of 513 MB; the same draft and tallies.
- **A publish or merge says the revision of the published graph that holds it.**
  - `POST …/branches/{id}/publish`, `POST /merge-requests/{id}/merge` and `POST /pulls/{id}/merge`
    answer `{outcome, commitId, revisionId, status: "completed"}`. `revisionId` is the `commitSeq`
    of the commit on `main`, which `?asOfSeq` and `GET …/revisions/{seq}` read `main` as of.
    `outcome` is `published`, or `unchanged` when nothing was committed: `commitId` and `revisionId`
    are then `main`'s head (below, under Changed).
  - One large enough to run as a job answers `202` with a `statusUrl`. The job
    (`GET …/publish-jobs/{jobId}`) has `outcome`, `commitId` and `revisionId` once it is
    `completed`.
  - An import that publishes itself (`autoPublish`) gets the same from the job that
    `summary.publish.jobId` names. The reference connector reports it.
- **Draft retention: a merged or abandoned draft's changes are removed after 30 days.**
  - The draft's record stays: its name, owner, commits and review. A merged draft's changes are in
    the published graph, which the publish copied them to, so main's history, credits and reverts are
    unaffected. As with a squash-merged Git branch, the draft's intermediate commits stay listed but
    no longer have content.
  - System administrators set the window live for the platform, and workspace administrators for
    their workspace: **Keep closed drafts' changes for**, in Admin → Versioned graphs → Settings →
    Drafts & history or the workspace's **Versioned graphs** tab, from 1 to 3650 days or for good.
    The default is `GRAPHVER_DRAFT_RETENTION_DAYS`. A change after which the next sweep would remove
    drafts' changes must be acknowledged first.
  - The versioning worker removes drafts in windows during its hourly sweep, for at most 5 minutes a
    sweep. A draft with an open review or a running job is kept, and so are drafts of a deleted or
    frozen graph.
  - Reading a removed draft's changes (its diff, state, change list, an export) answers
    `410 draft_pruned` instead of an empty diff. Branch reads say `prunedAt`.
- **`IMPORT_UPLOAD_CONCURRENCY`** (8): import files one API process takes in at once. One more
  waits up to 30 s for a slot, then is answered `429` with `Retry-After: 15`, before any of it is
  read, so a burst of large files can't take the object store's (or the database's) bandwidth from
  everything else. The Import dialog and the reference connector retry it.
- **One change that can't be written to the fast read layer no longer holds back the graph.**
  - A projector statement that still times out for a single entity, after its retries, is held
    back (`projection_quarantine`), and the rest of the publish lands. An edge to a node held back
    that the fast read layer does not have yet is held with it, and written once the node is; an
    edge to a node it has, whose own update is held, is written.
  - Later passes retry it first, and a caught-up graph retries it every 5 minutes. A held delete of
    an edge where it was stays held when the edge is written where it now is. A rebuild that
    resumes from where its last pass stopped retries what that pass held.
  - A rebuild while anything is held rebuilds the lineage summaries too. So does a rebuild a
    graph starts on its own after a publish that moved them, as the heal it replaced did. Each is
    recorded (`projection_state.rollup_state.moved`) until a rebuild publishes, so a rebuild that
    fails first does not lose it.
  - **Data health** lists what is held back and why ("Held back"); the watermark carries it as
    `quarantine`, for a graph being projected. A graph unloaded, waiting for memory or trashed is
    retried by nothing, so neither lists it, and `graphver_projection_quarantined` leaves it out.
  - While any change is held, passes publish `unverified`.
  - `GRAPHVER_PROJECTION_QUARANTINE=0` restores the old behaviour.
- **An import says what its rows find their entities by: `identifier`.** On `POST …/imports`,
  `…/imports/uploads/{id}/complete` and `…/imports/validate`:
  - `identifier=entity_id`, the default (`GRAPHVER_IMPORT_IDENTIFIER`): an entity id of the graph,
    else the urn, the identifier property, a field the type matches imports by, then a unique
    qualifiedName, as before;
  - `identifier=urn`: an entity id of the graph, else the urn, and nothing else;
  - `identifier=prop.<name>`: an entity id of the graph, else the row's value of a property of your
    own, such as `prop.external_id`, as Salesforce's external ids and Dataverse's alternate keys
    do. An edge names its ends `source.<name>` / `target.<name>`. The first import naming the
    property indexes it, reading every node once; each later one reads only the version log since,
    so a node made or edited in the app is found by its value, never made again. A value two nodes
    hold refuses its rows (`duplicate_value`), and so does a new node's urn that another node holds
    (`two_entities`: send that node's entity id to change its value); a deleted node named again by
    its last value comes back under its id. A draft behind main matches by the values it holds: a
    node main changed or deleted after the draft's base keeps its value there. At most
    `GRAPHVER_MAX_MATCHING_PROPERTIES` (10) a graph; not on a fork yet.

  The job keeps it (`identifier` on the job), and a resumed job keeps it too. Anything else is
  `422 invalid_identifier`, saying what it may be. Whichever it is, an entity's id never changes.
- **A replace import that would delete the graph and make it again is refused** before it deletes
  anything. That is what a file whose rows name their entities by another key looks like: its rows
  match nothing, so the run deletes the scope and makes it anew, every id and its history with it.
  - In a scope of at least 1,000 entities, a replace that would delete at least half of them and
    create at least half as many fails with `mass_delete_blocked`; its rows stay on the draft.
    The scope is counted on the main its draft reads (a fork's with its parent's), and what the
    draft makes is all it holds beyond that main, so a view's replace by other keys is refused
    too, and so is the same file sent again into its draft.
  - The job's `summary.replaceGuard` says what it would have done and the limits in force; the
    message says to check the identifier, or to send `allowMassDelete=true`, which deletes all the
    same (anyone who may run the import may send it).
  - A whole-graph replace whose first node window, whatever its size, finds an entity for fewer
    than 5% of its rows, in a graph of at least 1,000 entities, stops there, with
    `identifier_matched_nothing`, instead of reading the rest of the file first, unless it was sent
    with `allowMassDelete=true`.
  - The operator sets the limits: `IMPORT_REPLACE_GUARD` (on), `IMPORT_REPLACE_GUARD_MIN_LIVE`
    (1000), `IMPORT_REPLACE_GUARD_DELETE_FRACTION` and `IMPORT_REPLACE_GUARD_CREATE_FRACTION` (0.5),
    `IMPORT_REPLACE_MIN_MATCH_FRACTION` (0.05); Helm `config.imports`. A workspace admin may set a
    data source's own over them (below).
  - In the import dialog, **Replace anyway** imports the file again into the same draft with
    `allowMassDelete`, so its deletions are staged for review. A view's refused replace places what
    it made in the draft's copy of the view first, as a completed one does, so once published the
    view shows the file's entities.
- **Look up what your own ids name, without importing:** `POST …/graphs/{gid}/identities/resolve`
  `{identifier, values}` answers each value's entity id on the published graph as an import naming
  that identifier would find it (`found`, `none`, or `duplicate` with both ids), up to 10,000 a
  call; on a fork, what it inherits from its parent included. Clients of the entity-id writes
  (`POST /graph/changes`) map their system's ids first. An API key may call it.
- **`/bulk-ingest` and `/sync` give new entities the import's ids.** A new node or edge takes a
  `urn:uuid:`: one the row brings, kept; else derived from its urn (as an import by urn derives
  it) or its own id, an edge's from its ends and type. Every path that adds entities to a
  versioned graph now gives the same kind of id, and the same row sent through any of them names
  the same entity: a sync of the rows a bulk ingest or an earlier sync took changes nothing, a row
  with no urn included, whatever urn its node has been given since. Entities made before keep their
  ids (a provider urn, `ent_…`, `sync:e:…`): a sync still finds them by their urn, their ends, or the
  id they have, and updates and deletes them. A row with no urn that names a node by an id from
  before is taken as it comes, as it always was: a node an earlier `/bulk-ingest` gave its id as its
  urn loses that urn on its first sync, as it did then. One a sync deleted that a later sync sends
  again comes back under its id. Enabling version control still keeps a provider's urns as ids.
- **Imports that publish themselves pull main when it moved under them.** Several connectors (and
  people) can work on one data source at once, each in a draft of its own. When main moved while
  an import ran, its draft now pulls main — the field-level merge of "Pull latest" — and publishes
  once it pulls clean, when its publish is queued and again inside the publish job when it runs, so
  the job a connector follows ends published or refused with the reason (up to three pulls):
  - entities two imports made alike (same urn or matching value, so the same derived id) merge as
    one; updates of different fields merge;
  - a field both sides changed differently waits for review (`summary.publish.reason.type:
    conflicts`);
  - what main gained meanwhile stays, even in a field the file carries unchanged;
  - a draft of any size pulls: past 200,000 changes ("Pull latest" too), reading only the
    entities main changed as well, never the whole draft.
  Before, any import whose data source was published to meanwhile stopped at `not_up_to_date`.
- **A graph's own import settings.** A workspace admin sets, in the data source's settings
  (**Open settings** on its Versioning tab, under **Imports**), what its imports' rows are matched by
  when an import names no `identifier`, and the replace guard's limits, each over the workspace's
  and the platform's:
  - `GET …/graphs/{gid}/import-settings` (an API key may read it) says what holds and where each
    comes from, and lists the properties its imports match by, with how far each index is caught
    up; `PUT` sets them (`"inherit"` goes back to the workspace's or the platform's), recorded in
    the activity log. Both are deprecated now, for the graph's settings (above).
  - An import resolves them when it is made and keeps them (`importSettings` on the job), so a
    resumed job runs under what it started with. A fork's are its parent's, but a fork can't
    match by a property yet: where the default is a `prop.<name>`, a fork's imports match by
    `entity_id`, from `fork` (`effective.sources.identifier`, `identifierSource`), and its import
    dialog says so. The data source's identifier property stays: it holds the urn, and a fork's
    imports match it as `urn`, as its parent's do.
  - The import dialog's **Match existing items by** (Entity ID, URN, or a property) starts at the
    graph's default, and says when a property is indexed first.
- **Every refused import row carries a code** beside its reasons, in the preview and the dry run:
  `no_key`, `two_entities`, `duplicate_value`, `changed_since_export`, `named_already`,
  `invalid_type`, `missing_type`, `end_not_found`, `end_refused`, `edge_moved`, `write_refused`,
  `invalid_row` (and `already_gone` for a delete with nothing to delete). A client acts on the code
  instead of parsing the words.
- **Projection metrics** on the versioning worker's scrape endpoint (`:9100/metrics`):
  - `graphver_projection_passes_total{outcome}`;
  - per-statement durations and splits;
  - the fleet's lagging graphs, the worst lag in commits and in seconds;
  - what is held back.
  Three alerts and a runbook ("Projection behind or holding changes back") come with them.

### Changed

- **`defaultResidency` is now the class every graph inherits.** The residency policy's
  `defaultResidency` was the class a new graph got. It is now the platform's **Residency class**:
  a graph with no class of its own takes its workspace's, else the platform's, and follows a change
  to either. A residency policy `PUT` that changes it is refused (422 `invalid_residency_policy`,
  field `defaultResidency`); sent back unchanged, as a client that echoes the whole policy sends it,
  it passes. Set it in Admin → Versioned graphs → Settings → Memory & residency. Each graph's class
  in force stays on its row (`projection_state.residency`), where the evictor reads it: a save
  writes it, and each capacity pass puts it back in step before it plans.
- **An environment value outside its setting's range is held to the range, and says so.** The
  nearest end of the range is in force, the setting shows why (`env_out_of_range`), and the API and
  the versioning worker log a warning naming the variable at start-up. A value the setting can't
  take at all (`GRAPHVER_READ_MODE=fastest`) is logged too, and the built-in default applies
  (`invalid_env`). So `GRAPHVER_DRAFT_TTL_DAYS=0`, which closed every idle draft at the next sweep,
  is now held to 1 day; set **Close idle drafts after** to **Forever** instead.
- **A feature switch reaches every server within about two seconds**, where it took up to 30. Each
  process asks Redis at most every two seconds whether a save moved the switches' generation
  (`features:gen`), and reads them again every 30 seconds without Redis. A saved setting reaches
  every process the same way (`settings:gen:versioned-graphs`).
- **A workspace's read mode reaches its graphs' reads.** Every reader of the read mode resolves it
  for the graph, graph → workspace → platform, from its process's settings, with no query on a read.
  A save of it moves the routes of the graphs it reaches, so the next read goes by it.
- **Keep serving, switch when ready writes in place while New-version builds is off, and says so.**
  It was reported as the mode in force, and held what the projector writes inside a request to the
  build threshold, while every change was in fact written in place. Now the mode in force is Keep
  serving, update in place, while the switch is off (`builds_off`) and on a connected graph, whose
  copy is its owner's (`connected_graph`). The watermark and the sync status carry `readMode` (in force),
  `readModeDeclared`, `readModeSource` and `readModeWhy`, and the inventory `readModeEffective`,
  which it filters by.
- **A settings save must acknowledge some warnings.** One that removes what can't be brought back
  (the changes of the closed drafts the next sweep would remove, `drafts_removed`), or moves a
  high-risk setting the riskier way (`risky_change`), is refused with 409
  `acknowledgement_required`, naming each warning, unless the request lists their codes in
  `acknowledge`. The review asks you to acknowledge each before it saves.
- **Reads of a versioned graph no longer ask Postgres where to go.** Each read looked up its
  graph, main branch, pin and watermark: five checkouts of the route pool and about eight
  statements, so Postgres' load grew with every reader. With 200 readers of a graph of 1M nodes and
  2M edges, CI's Postgres ran out of connections. Each process now keeps a graph's route and reads
  it again, in one query, only once a write has moved it, which a write says in Redis as its commit
  returns. A read checks that in one round trip. "Always the latest" stays exact: a read that starts
  after a publish has returned reads the new version, in any pod.
  - A write that couldn't tell Redis (or one made outside the app) is seen within
    `GRAPHVER_ROUTE_CACHE_SECS` (5 s). `0` turns the cache off.
  - A reader that can't reach Redis routes from Postgres, as before.
  - An eviction drops its key only once readers have been told. Otherwise the graph stays as it was.
  - Measured with it in CI: 200 readers of that graph, as 10 processes of 20, read 2.28 million
    times with no read failing, in every read mode that landed.
  - Watch `graphver_route_cache_total{outcome}` and `graphver_route_announce_failed_total`.
  - `docs/SCALING_CONCURRENT_USERS.md` §4.9 has the cost per read, and §4.1 now counts the route
    pool (3 + 2 per process) against `max_connections`.
- **A moved graph keeps its previous key for Keep the previous copy for.** The setting
  (`updates.retireGraceSecs`) said it applied to moves, but a move kept the key for
  `GRAPHVER_RETIRE_GRACE_SECS`, the setting's default; a move now takes the setting in force, as a
  build's switch does.
- **A large change is written in place for a graph that must keep its key.** A build switches
  readers to a new key: for a data source whose lineage summaries live in a graph named from its key
  (dedicated mode), the summaries were left behind, and readers of the new key found none until a
  rebuild; for a key other data sources read, they went on reading one nobody writes. Such a graph,
  or one where that can't be read, now has a large change written in place, and is rebuilt in place.
- **The projector's poll takes builds first**, and takes up a graph that is building whether or not it
  is behind, so a rebuild or a move of a graph that is caught up moves on without a nudge.
- **The projector holds a page at a time from 100,000 rows or entities.** A publish window of more
  than 100,000 version rows (was 200,000) is written a page at a time, and a full reconcile (a
  first seed, a rebuild, a heal, a build's seed) of more than 100,000 live entities (was 500,000)
  compares a page of each side at a time. Held whole, a rebuild of 100,000 nodes and 100,000 edges
  peaked at 667 MB in the versioning-scale run, and a rebuild just under the old threshold would
  have held about 1.4 GB; a page at a time holds about 230 MB at any size.
- **A replace never deletes what its file names.**
  - **Refused rows.** A refused row used to protect only the entity it had matched, so a replace
    sent on with `maxRefusedRows` deleted the node a `no_key` row named by its urn, and edge rows
    lost the ends their file had no node row for. A replace now keeps every live entity a row
    names: by any key it carries (its `entity_id`, its urn, its value of the property, an edge
    row's own id and ends), and every node an edge row names as an end. They are recorded per job
    in `import_mentions`.
  - **Cascaded edges are counted.** A node a replace deletes still takes its edges with it in the
    same change, so no edge outlives its ends. Those it takes are now counted in
    `summary.edgesCascaded`; after the edge pass, they are only the edges reaching outside the
    replace's scope.
  - **The guard counts refused rows that matched nothing** beside what the replace made
    (`replaceGuard.refusedUnmatched`). A file whose rows can't be matched is refused whatever its
    budget, rather than deleting its scope and making nothing.
- **A replace's fail-fast checks small files too.** It ran only after a full first window of
  10,000 node rows, so a few hundred rows by the wrong identifier, which the guard measures against
  the whole graph, could delete a large one. It now runs after the first node window, whatever its
  size.
- **A `rows_refused` failure says where its rows were refused** (`phase: nodes` when any node row
  was). It used to report the job's last phase, `edges` for any file with edge rows.
- **A delete row that names nothing its identifier reads is refused (`no_key`).** It used to read as
  "already gone", whatever the graph held.
- **A refused edge row protects the edge it names.** Refused for its type or its ends, a row naming
  a live edge by its own id keeps that edge and its ends. By a property alone, an edge row naming
  its ends by urn keeps both ends and the edge between them.
- **A view's replace held for its refused rows places what it made in the view,** as a guarded one
  does.

- **A publish, merge or import that changes nothing says `unchanged`, instead of a blank commit.**
  Nothing is committed when nothing changed, and that was so before; but the answer named a
  commit anyway: `""`, or the draft's own head, which isn't on main. Following an import never
  gave its commit at all.
  - Every publish and merge answer, inside the request or as a job (`POST …/branches/{bid}/publish`,
    `…/merge-requests/{id}/merge`, `…/pulls/{id}/merge`, `GET …/publish-jobs/{jobId}`), now carries
    `outcome`: `published`, with the `commitId` it landed as; or `unchanged`, with main's head as
    `commitId`: the commit that already holds the content, not one this made. `revisionId` is that
    commit's revision either way: the new commit's, or main's head, which doesn't move.
  - A job recorded before this is read the same way: a commit that isn't on main is `unchanged`,
    naming the commit at the revision the job recorded, else main's head.
  - An import's `summary.publish` ends with its publish job, written in the same transaction as the
    job's finish: `published` with `commitId` and `revisionId`, `unchanged`, or `skipped` with the
    reason, keeping `jobId`, `pulls` and `refusedRows`. A refusal of any kind is noted, not only a
    refused pull. An import that changed nothing notes `unchanged` with main's head as `commitId`
    and `revisionId`. Reading the import alone now tells you how its publish went.
  - A review merged with no change records no resulting commit (it recorded its draft's head).
  - The app took a queued publish that changed nothing for a failure ("Publishing failed"); it is a
    success now, and the receipt reads "Already live — the published graph had these changes", with
    no version to open. The reference connector reports `published` or `unchanged`.

- **A graph being updated keeps showing the version it last finished, complete, and says so.**
  After a publish or an import, or while its fast read layer was rebuilt, a versioned graph's reads
  went to Postgres, which composes the graph without its lineage summaries: the canvas drew the
  items and almost none of the connections between them, and nothing said why.
  - Reads now stay on FalkorDB at the version it last published until the newer one is written,
    for the canvas, a draft over it, the neighbors read and native queries alike. A rebuild in
    place keeps serving the version the key held.
  - The view header's sync chip says an earlier version is showing, which, and what is being
    written: "Showing an earlier version · updating…" (Business view), "Showing #12 · writing #14"
    or "Showing #12 · rebuilding 45%" (Technical view), with which and until when on hover. The
    canvas bar's read-route chip says the same in the Technical view.
  - When the newer version is in, the view refetches it by itself, for every viewer and canvas.
  - Postgres serves main only while FalkorDB holds no version of it: a graph just enabled, moved to
    another key, or unloaded.
  - The watermark and sync status report `served` and `servedRevision`: the version reads show.
  - This is what the read modes that keep serving do. Always the latest, the default (above), reads
    the newest version from Postgres meanwhile, as reads always have.
- **An imported node keeps the urn its file gives it.** It was stored under the id derived from
  the urn, which became its urn too, so exports and search showed a `urn:uuid` instead of the
  source's name. Its id is still derived from the urn, so a re-import finds it the same way. A node
  given no urn, or a `urn:uuid` another entity holds, has its id as its urn, as before.
- **A node row that names nothing a later import could find it by is refused** (`no_key`): only
  the file's own `entity_id`, or only a unique field's value. It was created again by every import,
  and a replace then deleted the one before it, so the node's history began again each run.
- **An export's `urn:uuid` entity id is kept** as the new node's id when no entity of the graph
  holds it, so an entity keeps one id from one environment to the next.
- **A new imported edge's id is derived from its ends and type** (v5), where it was minted (v7): the
  same edge sent again, from another file or draft, or after a delete, is the same edge.
- **People publish past automation.** A draft behind Published publishes and merges without a pull
  when only automation moved Published (a service account, the platform, or any API key) and none
  of it touched what the draft changes, or met it at an edge.

  Otherwise `409 not_up_to_date` now says why: `reason` is `people`, `overlap` or `size`.
  Freshness says `behindByPeople`, `pullRequired` and `pullReason`. The canvas says calmly when
  automation alone moved Published, and what to do when a pull is needed.
- **`POST /graph/commands/batch` is one commit per request** on a versioned graph, not one per
  command.
  - A busy or paused graph lands none of the commands, so the batch can be resent as it was.
  - A batch the store refuses as a whole runs command by command, as before.
- **What an import leaves in Postgres is cleaned up sooner, and on time.**
  - A finished, failed or cancelled import's staged rows (3.4–7 times its file), and a failed
    import's file, are kept 3 days after it ends (`IMPORT_STAGING_GC_DAYS`, was 7; `1` keeps them a
    day; Helm `config.objectStore.stagingGcDays`).
  - The versioning worker sweeps hourly (`GRAPHVER_DRAFT_SWEEP_SECS`, was daily), so what is due
    goes within the hour: an uploaded file 24 h after it arrived, not up to 48.
- **An import's file is cut off only when it stops arriving.** On `…/imports` and
  `…/imports/uploads/{id}/parts/{n}`, every piece of the body moves the 120 s deadline on
  (`HTTP_TIMEOUT_VERSIONING_SECS`), so a file takes as long as it takes, and one stalled for 120 s
  is cut off. A part no longer has to arrive within 120 s in all.
- **The frontend's nginx and the Helm ingress pass an import's file on as it arrives**, up to
  10 GiB on those two routes, instead of writing it to their own disk first. Every other `/api/`
  route keeps its 100 MB limit at nginx.
- **The projector's whole-graph verify runs at most every 5 minutes per graph** on incremental
  passes (`GRAPHVER_PROJECTION_VERIFY_INTERVAL_SECS`; `0` = every pass). It always runs on a full
  seed, a dropped write, or after a verify that healed or failed.

### Deprecated

- **The old settings endpoints**, for the settings API:
  - `GET`, `PUT /api/v1/admin/versioning/build-policy`, `…/residency-policy` and
    `…/draft-retention`, and `POST /api/v1/admin/versioning/residency-policy/preview`;
  - `PUT /api/v1/admin/versioning/graphs/{gid}/read-mode`;
  - `GET`, `PUT /api/v1/{ws}/versioning/drafts-policy` and `…/data-sources/{ds}/drafts-policy`;
  - `GET`, `PUT /api/v1/{ws}/versioning/graphs/{gid}/import-settings`.

  They keep working for one more release, saving through the settings store, so their changes show
  in the history with everyone else's. Every answer says it is deprecated: `Deprecation: true`, and
  a `Link` header naming the route that replaces it (`rel="successor-version"`). The guide's "If
  you used the old endpoints" maps each one.

### Fixed

- **Every wizard reads at AA contrast and fits a phone** (a view, a workspace, a data source and
  the others built on the same frame): Next and Save are a darker indigo, completed steps a darker
  green, the step line under the title is easier to read, and on a phone the paddings shrink and
  the steps no longer push Back, Cancel and Next off a short screen.
- **The upgrade no longer stops on a database stamped `20261112_1700_gv_ps_served`.** An image
  built from this work on the morning of 12 November stamped that id. The served column's
  migration was then renumbered to `20261112_1800_gv_ps_served`, with
  `20261112_1700_gv_ps_pressure` put before it, so every later image refused the database
  ("alembic_version records '20261112_1700_gv_ps_served', which this image's migration chain does
  not contain"). `alembic/env.py` now resumes such a database from `20261112_1600_import_settings`:
  the upgrade adds the pressure column it lacks and finds the served one already there.
- **The upgrade waits out the running release's locks instead of failing.** Each migration that
  alters a table the release reads waits at most 5 s for its lock, and gave up whenever a publish
  or an import held the table longer: the upgrade Job exited 1 with `LockNotAvailable`, and every
  service waited on it. `synodic-upgrade upgrade` now runs such a migration again, after pauses
  that let the release's queries through, for up to 180 s (`--lock-retry-secs`). Each time it logs
  the transactions open longer than the wait.
- **Rebuilding or seeding a graph with a very large container no longer stalls.** For a node
  with hundreds of thousands of relationships, FalkorDB walked all of them on every lookup of one.
  In the 1M nodes + 2M edges scale run, a root with 500,000 children made the lookups run out of
  their budget, and the rebuild ran for more than four hours without finishing. That held whether
  the ends were written in one pattern or each in a MATCH clause of its own. Every lookup or delete
  of a relationship now finds both ends first, and a `WITH` binds them before the relationship is
  matched between them. This covers rebuilds, reseeds, builds' seeds, window deletes, and the
  lineage summaries' reads and deletes. Measured on FalkorDB 4.18.11, from a node with 200,000
  children, a row now costs 0.009 ms where it cost 71 ms, as from a node with one relationship.
- **A rebuild never holds a hub's relationships whole.** It read what FalkorDB holds 20,000
  source nodes at a time, so a page holding a node with 500,000 children came back as one result,
  about 353 MB in the projector before its lookup in Postgres. Each page is now read 50,000
  relationships at a time.
- **A window under a large container reads a few of its children, not all of them.** The lineage
  summaries ask whether each end of a containment change, and of lineage, holds a live child. They
  read every child's edge to find out, twice a window: 500,000 rows from Postgres for a container
  of 500,000 children. They now read at most 256 of each node's, and read the rest only when none
  of those is live.
- **The relationship drawer reads a hub's relationship directly.** Reading the relationships
  between a few known entities bound both ends, but in the same query part, so FalkorDB still
  walked every relationship of the source: 61 ms a call from a node with 200,000 children. A
  `WITH` now binds the ends first: 0.27 ms.
- **A graph switched to a new key gets its lineage summaries.** The summaries job asked for at the
  same commit as an earlier one was answered with that job, which had written the old key, so the
  new key never got them — after a build's switch, and after a move in place. The ask now names the
  key. What a switch owes the job is recorded with the switch, so it is asked for again should the
  pod stop right after.
- **Residency no longer counts a building graph as room it can free.** The evictor leaves a graph
  alone while it builds a new version beside its key, but the capacity plan counted its memory as
  freeable.
- **Lineage summaries the projector keeps between batch runs stay the job's cells.** A node whose urn
  changed kept its summary cells keyed by the old urn, so the next summaries job made a second cell
  beside each; a retyped node's cells kept their old level stamps; a key whose summaries regime
  could not be read had a cube key's cells moved as if it were a boundary key's; a graph with
  lineage but no containment types got a cell per lineage edge that the job never stores; and
  lineage ending on a container (table to table) missed the job's cell at the container's own
  level, landing one level up or not at all. Each now matches what the job makes, or hands the
  window's cells to it.
- **Reads stay up while a large import lands.** A large import on a large graph could stop its
  reads, and others', for as long as the graph store took to catch up:
  - **Reads of a graph from Postgres can't take the platform down.** A graph the graph store held no
    version of was read from Postgres, the whole graph per read, with no limit: a few such reads
    held every database connection, and every versioned graph in the process answered 503. Each
    read now holds a place among a bounded number per graph and per process (past them, `429`) and
    is cut off past a statement limit (`503 graph_read_busy`, retryable); the lookups that route
    reads run on a small pool of their own; and a FalkorDB that can't be reached fails only the
    reads that need it.
  - **A graph that serves a version keeps serving it.** A graph published before this release had
    no record of the version its key holds, so its first rebuild sent its reads to Postgres for the
    whole rebuild; the record is now filled, and restored from the key when missing. A replay that
    would have reloaded such a graph into a fresh key reconciles it in place. Eviction leaves alone
    a graph whose large window is half written, and keeps room for the rest of it. A fork reads its
    root's key at the version the key holds whole, instead of from Postgres whenever the root had
    published since.
  - **The projector's writes yield to reads.** No projector write runs longer than 10 seconds on
    any FalkorDB mode (a minute on a standalone or Sentinel one before); each aims at half a second;
    and after each the projector pauses a quarter of what it took, twice what it took while reads on
    that node are starving. Readers whose deadlines run out while it writes are told to retry, not
    that the node is failing over.
- **An import's publish job that found its draft merged with no commit of its own completes.** When
  the draft merged under the job's pull (an earlier attempt published it) and that publish
  committed nothing, the job read the empty answer as "not merged" and failed with a refusal.
- **An import's publish note keeps `refusedRows` through its pulls.** Each pull's progress note
  replaced the note, dropping how many rows the import went on without.

- **An export's plan answers within 5 s, whatever the graph.** On a large graph, the Export
  dialog's first request (`GET …/exports/plan`) could outlast the gateway in front of the app and
  come back 504 each time it was asked. Only a whole published graph was counted at once, from its
  head pointers. A draft, a fork, a past revision, a view or a selection was counted page by page
  for up to 20 s, with the clock checked only between pages. A view's entities were found first, with
  no limit at all: 43 s for a view that inherits a 1M-node graph. The budget
  (`GRAPH_EXPORT_PLAN_BUDGET_SECS`, now 5 s, was 20) covers every read, including the one under
  way. Whatever isn't known by then comes back `null`. The export still starts, and its job counts
  what it writes.
- **A graph read at an earlier commit streams from its first page.** A past revision, a draft
  behind main and every fork read `main` as of an earlier commit. Postgres planned that read for
  its whole result, scanning and sorting every version row before the first page: 2 s for 1.2M
  versions, spilled to disk, and longer with every commit. A layer whose statement Postgres had
  cached with a generic plan did the same. The read now goes through a cursor declared in SQL, which
  Postgres plans to start fast, so its first page comes in about 0.04 s. This holds for the plan,
  the streamed download, the export job and a view package's data.
- **An imported delete takes what the node contains.** A row's `_op=delete` deleted the node and its
  edges but left its containment subtree, though the connector guide promised it. A replace still
  deletes only what its file leaves out: a child a row names stays.
- **A replace stopped by rows it couldn't apply says so.** Its job failed with
  `summary.failure.code: "internal"`, like a server fault; it now fails with `rows_refused`
  (action `fix_rows`), as the replace guard's refusals carry their own codes.
- **A removal token in a row's own field refuses the row.** `\N` in `description`, `displayName`,
  `edgeType`, `tags` and the rest was stored as the text `\N`; those fields are only replaced, so
  the row is refused (`invalid_row`), naming the field. In a `prop.<name>` cell it still removes
  the property.
- **A merged review's Files changed lists what the merge changed.** It merged the draft again
  against a published graph that already held it, so it was always empty. It now reads the merge's
  commit.
- **The data source's Versioning tab shows "N changes" again.** It read stats keys that commits
  never had.
- **"What changed" on the behind-Published strip counts changes.** It read node and edge counts that
  commits never had.
- **A file sent as a form was imported with the form's own lines in it.** `curl -F`, Postman's
  form-data and `requests.post(files=…)` wrap a file in a multipart form, and `POST …/imports`
  read the wrapping as the file's first and last rows. An import, an upload's start or a part sent
  as a form is now `415`, saying how to send the file's bytes as the body.
- **A file sent to `POST …/imports/uploads` was told only a byte limit or a validation error.** It
  is now taken as the upload's file (above); a JSON body too large to be a description (over
  64 KB) is told how to send the file instead.
- **An upload part of the wrong size says how the file is split.** A client that split a large file
  at another size, or sent it whole, had part 0 refused with only "This part is larger than the
  16777216 bytes it should hold." The `422` now names the size the part should be, the upload's
  `partBytes`, and how to ask for another. A part whose `Content-Length` shows it is the wrong size
  is refused before any of its body is read, instead of after 16 MiB of it was written to the store.
- **Resuming or completing a large upload no longer checks its parts one at a time.** They are
  looked up eight at a time, so an upload of thousands of parts on a bucket answers in seconds and
  stays well inside the request's 120 s.
- **`POST …/imports` no longer holds a database connection while its file arrives.** Its checks
  (the draft policy, the view) left their transaction open until the response, so every large
  file sent whole would have held one of the pool's connections for as long as it took to arrive.
- **A projection no longer stays "projecting" because FalkorDB timed out.** One statement past
  FalkorDB's write budget (6 s on a cluster with a 15 s node timeout) failed the whole pass. The
  window was replayed whole on every retry, and grew as commits landed, so a publish or import into
  a large graph could leave reads on Postgres until someone rebuilt the fast read layer.
  - Every chunked projector statement now splits in half on a timeout or memory refusal and sends
    the halves again, down to one row.
  - The width that worked is kept for the graph, and grows back slowly.
  - A hub node is deleted after its relationships, 10,000 at a time: in a publish, in the tombstone
    sweep, and in a rebuild, where a stale hub otherwise failed every pass, and a hub the key held
    twice kept the rebuild from publishing.
  - Each pass logs what its statements took.
- **No projector delete scans every relationship in the graph.**
  - An edge deleted in a publish is deleted, anchored on its ends, at every position it held:
    before the window, and wherever the window put it. That includes an edge created and deleted
    in one window after an earlier attempt wrote it.
  - The old fallback, which matched every relationship by id, is gone. A rebuild's deletes start
    from the relationship's source node.
- **A node whose urn changes is moved in place in the fast read layer,** with its edges and rollup
  cells. A second node was created under the new urn and the old one left behind, so the verify
  held every pass of the graph back until someone rebuilt it.
- **The tombstone sweep reads only the deletes since the last one,** with no payloads, instead of
  every delete in the graph's history.
- **A large publish or rebuild no longer has to finish in one pass.** A window too large to hold,
  and a rebuild of a graph too large to hold, record where they are after each page. A pass past
  5 minutes (`GRAPHVER_PROJECTION_PASS_MAX_SECS`) stops at a page and the next resumes there, so a
  crash or a restart loses one page, not the whole job, and other graphs get their turn. A rebuild
  pages the graph's heads by primary key instead of reading every version of it again for each
  page.
  - A window resumed so still tells readers to drop what they cached for nodes an earlier pass
    retyped or re-keyed, and verifies a write an earlier pass could not land.
  - A rebuild stopped so stays a rebuild: with Graph residency on, it is resumed, not loaded again
    into a fresh key as a first seed, also after a pass that failed or was cancelled after it.
  - A pass that went through its pages leaves nothing to resume, whatever its verify found, so a
    rebuild held back by its verify runs again from the start. An operator's rebuild, once
    accepted, also starts from the beginning, not from where a failed one stopped.
  - A rebuild reads the graph as of its own revision once a commit lands while it runs, so it no
    longer writes a second node for an entity that commit retyped or re-keyed, nor deletes or
    leaves out that entity's relationships.
- **A graph that cannot be brought up to date rebuilds itself.** The cases:
  - its verify finds the fast read layer short of history;
  - on a key the platform minted, it holds more than history after the sweep;
  - the same window has failed 3 passes in a row under pressure, with no other outcome between them
    (`projection_state.pressure_failures`): a connection failure or a held-back pass starts the
    count again.
  Such a graph is rebuilt in place on its own, instead of being healed inside the window's pass or
  held back until someone rebuilds it (`GRAPHVER_PROJECTION_ESCALATE`).
- **A projection's verify counts no longer scan the graph, and a failed count is not a pass.**
  - On a key the platform owns, the counts are FalkorDB's constant-time ones, less the derived
    labels and rollups.
  - On a customer's key, they are taken 20,000 node ids at a time.
  - A count that fails, which used to be recorded as a clean verify, now publishes as
    `unverified`, and the next pass verifies again.
- **An import never matches by urn alone because the data source's identifier couldn't be read.**
  A failure to read it read as "no identifier property", so rows that relied on it were created
  again. The job now waits it out and fails, resumably, and a dry run answers `503
  identity_unavailable` with `Retry-After`.
- **A failed projection waits out its backoff before it is tried again.** A nudge from a publish,
  and `project_now`, used to retry at once and replay the whole window against a store that had
  just failed it; a rebuild still runs at once. `project_now` projects a window of up to 20,000
  version rows inside the request (`GRAPHVER_PROJECTION_INLINE_MAX_ROWS`) and hands a larger one to
  the worker, rather than starting a pass its 10 s budget would cancel mid-write.
- **A large publish no longer rebuilds the lineage summaries of the whole graph.** A publish of
  more than 50,000 edge changes handed its summaries (`:AGGREGATED`) to the aggregation job, which
  reads every node and edge of the graph. That included any publish large enough to be projected
  a page at a time. Now a publish of any size moves them by delta, as a small one did:
  - its edges are read a page at a time, from the version rows' ends and types, never a payload;
  - what they change nets by summary cell in memory up to 200,000 cells
    (`GRAPHVER_ROLLUP_NET_MAX_CELLS`), and past that in `graphver.rollup_deltas`, so the
    projector's memory stays flat;
  - the cells are written a page at a time, after the publish's own writes have landed. A pass
    that stops part-way computes none;
  - new nodes inside containers are no longer counted as moved containers, so a large import of
    them no longer passes the move limit.

  Moving containers whose subtrees hold more than 50,000 entities still goes to the job
  (`GRAPHVER_PROJECTION_ROLLUP_INLINE_CAP`), and so does a window that overlaps one already applied.
- **A lineage-summaries rebuild the projector asks for is no longer dropped when a job is already
  running.** That job may have read the graph before the change that asked, so the summaries could
  stay wrong until something else asked. The ask is now kept (`projection_state.rollup_state`), and
  the projection worker asks again every 5 minutes (`GRAPHVER_ROLLUP_REASK_SECS`) until a job is
  queued; so does an ask that could not reach the aggregation service, or that its control plane
  answered with a server error (5xx). A source whose summaries
  live in a dedicated key already queued its own follow-up, and is unchanged.

### Upgrading

- **Migrations `20261116_1000_setting_values` and `20261116_1100_settings_import`** create the
  settings store (`setting_values`, `setting_changes`, `settings_imports`; new tables only) and copy
  every saved setting into it, keeping who saved it and when: New-version builds, the residency
  policy, draft retention, the drafts and reviews policies, data sources' import settings, and each
  graph's own read mode and class. The copy is idempotent, reads the old storage only, and waits at
  most five seconds for a lock. With a separate `GRAPHVER_DB_URL`, the versioning worker copies the
  graphs' values at start-up, once.
- **Rolling back.** For one release, every save writes the old storage too, so the previous image
  runs as configured, but for what the old storage has no place for: a workspace's values other
  than its drafts and reviews policy, the platform's values of the settings that were
  environment-only, a graph's values of those, and the platform's limits. Rolled forward again, take
  in what was changed through the old endpoints meanwhile:
  `python -m backend.app.services.settings legacy-diff --adopt`. `docs/MIGRATIONS.md` has the
  details.
- **Migrations `20261119_1600_merge_settings` and `20261119_1700_review_rules_store`** join the
  settings store's two revisions to `main`'s chain (the merge runs nothing), then copy each
  workspace's and data source's review rules (`review_required_approvals`, `review_threads_hold`)
  into the store once, as the import above copies the rest: an old 0 approvals is "everyone asked",
  and the old columns are written for one release too. `20261122_1300_merge_rules_store` joins
  that line to `main`'s newer head, `20261122_1200_gv_job_notices`, and runs nothing.
- **Migrations `20261116_1200_graph_watch` and `20261119_1800_merge_graph_watch`** add `graph_seen`
  (how far each person has looked at a versioned graph) and `graph_watches` (what they watch in it),
  new tables only, then join that revision to the settings line's head (the merge runs nothing).
  `20261122_1400_merge_watch_rules` joins it to that line's newer head,
  `20261122_1300_merge_rules_store`, and runs nothing too. **`20261123_0100_graph_watch_told`**
  adds `graph_watch_told` (a new table, with a row for each graph watched already): how far each
  graph's watchers have been told. The versioning worker's projection lane tells them, a few seconds
  after a publish, which no longer waits for it; with that lane off, nobody is told.
- **Migrations `20261113_1000_gv_ps_served_fill`, `20261113_1100_build_policy`,
  `20261113_1200_gv_ps_window_rows`, `20261113_1300_gv_ps_read_mode` and
  `20261113_1400_gv_ps_candidate`** fill `projection_state.served_commit_seq` where a graph's key
  holds a published version, and add `platform_settings.gv_build_policy` and `projection_state`'s
  `window_rows`, `read_mode` and build columns (nullable; start-up adds them to a separate
  `GRAPHVER_DB_URL`).
- **The read mode defaults to Always the latest** (`GRAPHVER_READ_MODE=latest`): a graph behind
  its head is read from Postgres until FalkorDB holds the newest version, as reads have always
  worked. To keep serving the last finished version while a graph catches up, choose **Keep
  serving, update in place** for the platform, a workspace or the graphs that need it.
- **Each web process opens up to five more graphver connections**, for routing reads
  (`GRAPHVER_ROUTE_POOL_SIZE` 3, `GRAPHVER_ROUTE_POOL_MAX_OVERFLOW` 2): count them toward Postgres'
  `max_connections`.
- **A reconcile of a graph of 100,000 to 500,000 live entities that changes anything hands its
  lineage summaries to the aggregation job**, as larger graphs' always have, instead of moving them
  itself. `GRAPHVER_PROJECTION_RECONCILE_STREAMED_ABOVE=500000` and
  `GRAPHVER_PROJECTION_PAGED_ABOVE=200000` restore the old thresholds, at the memory above.
  `GRAPHVER_PROJECTION_CANDIDATE_ABOVE` (New-version builds) keeps its default of 200,000.
- **Keep `GRAPHVER_READ_MAX_LAG` at `-1`** (the default), the default of **Most versions
  behind**. It caps how far behind a graph that reads in place or beside may be served; a graph
  that should always show the newest version chooses Always the latest instead.
- **Migration `20261113_0900_gv_import_mentions`** adds `graphver.import_mentions`, an empty table
  (`create_schema_and_partitions` makes it for a separate `GRAPHVER_DB_URL`). Without it, a replace
  keeps only what its rows matched, as before.
- **Two import changes a client may notice:**
  - a delete row with no key its identifier reads is refused (`no_key`) rather than "already gone";
  - a replace's fail-fast now also stops a small file whose rows match almost nothing in a graph of
    1,000 or more (`identifier_matched_nothing`). One sent with `allowMassDelete=true` goes on as
    before.

- **When a publish or merge changes nothing, `commitId` is main's head, not `""`; read `outcome`.**
  It names the commit that already holds the content, not one this made, so a client that reverts
  or diffs `commitId`, or takes any `commitId` for a new commit, checks `outcome == "published"`
  first. One that compared it with `""`, or took a blank (or a draft's commit) for a failure,
  checks `outcome == "unchanged"` instead. An import's `summary.publish.state` can now also read
  `published` once its publish job ends (it stayed `queued`), so a client that followed the job
  when it read `queued` keeps working, and one that reads the import later finds the end there.

- **Reads of a graph being updated show the version before the update until it is written**, in
  the read modes that keep serving (Always the latest, the default, reads the newest version). A
  client that reads its own change right after publishing it should poll
  `GET …/graphs/{gid}/watermark` until `served` reaches the `revisionId` its publish returned.
  `GRAPHVER_READ_MAX_LAG=0` restores the strict rule (the head only; reads go to Postgres while the
  graph catches up). Migration `20261112_1800_gv_ps_served` adds `projection_state.served_commit_seq`
  (nullable, no rewrite); a separate `GRAPHVER_DB_URL` gets it at start-up. Every graph starts with
  none, and a graph behind its head serves its watermark until its next pass publishes.
- **Two import changes an integration may notice:**
  - A node row that gives only the file's own `entity_id` (no urn, identifier value, matching
    field or qualifiedName) is refused with `no_key`, and so is an edge to it. Give such rows a urn.
  - An imported node's urn is the one its file gave, not the derived id. A client that read a
    node's urn as its id should read its `entity_id`.
- **New ids from `/bulk-ingest` and `/sync` are `urn:uuid:`s.** A client that read a new node's
  id as its urn should read its `urn` (it is stored as given) or its `entity_id`.
- Migration `20261112_1700_gv_ps_pressure` adds `projection_state.pressure_failures` (integer,
  default 0, no rewrite). A separate `GRAPHVER_DB_URL` gets it at start-up.
- Migration `20261112_1600_import_settings` adds five nullable columns to `workspace_data_sources`
  (`import_identifier`, `import_replace_*`) and `jobs.import_settings` (nullable JSONB); no rewrite.
  Every data source starts with none set, so imports run under the platform's settings as before. A
  separate `GRAPHVER_DB_URL` gets the jobs column at start-up.
- Migration `20261112_1500_gv_entity_keys` adds the tables `graphver.key_index` and
  `graphver.entity_keys` (empty). A separate `GRAPHVER_DB_URL` gets them at start-up. The first
  import that names a property reads every node of its graph once to index it.
- **The replace guard is on.** A recurring replace that deletes and re-creates most of its scope
  each run now fails instead. Fix the file's keys (or `identifier`), or send `allowMassDelete=true`
  for a run that really replaces everything. `IMPORT_REPLACE_GUARD=0` turns it off. Migration
  `20261112_1400_gv_job_mass_delete` adds `jobs.allow_mass_delete` (nullable, no rewrite); a
  separate `GRAPHVER_DB_URL` gets it at start-up.
- Migration `20261112_1300_gv_import_row_code` adds `import_rows.code` (nullable text, no rewrite).
  A separate `GRAPHVER_DB_URL` gets it at start-up.
- Migration `20261112_1200_gv_ps_rollup_state` adds `projection_state.rollup_state` (nullable
  JSONB, no rewrite). A separate `GRAPHVER_DB_URL` gets it at start-up.
- Migration `20261112_1100_gv_rollup_deltas` adds the table `graphver.rollup_deltas` (empty). A
  separate `GRAPHVER_DB_URL` gets it at start-up.
- Migration `20261112_1000_gv_proj_quarantine` adds the table `graphver.projection_quarantine`
  (empty) and `projection_state.quarantine_next_at` (nullable text, no rewrite). A separate
  `GRAPHVER_DB_URL` gets both at start-up.
- Migration `20261110_1000_gv_commit_prov` adds `commits.actor_kind`, `api_key_id` and
  `correlation_id` (nullable text), and `jobs.provenance` (JSONB). It adds no rows and rewrites
  none; an older commit is classed from its actor. A separate `GRAPHVER_DB_URL` gets the same
  columns at start-up.
- Clients that read `409 not_up_to_date` can use its new `reason`. A draft that is behind only
  automation, on nothing it changes, is no longer refused.
- The Helm chart's ingress annotations change: `proxy-body-size` is `10g` (was `32m`) and
  `proxy-request-buffering` is `off`. A values file that sets its own annotations should take both.
  A proxy of your own in front needs the same on the import routes for a file sent in one request
  (`…/imports`, `…/imports/uploads` and `…/imports/uploads/{id}/parts/{n}`; in nginx,
  `client_max_body_size 10g; proxy_request_buffering off;`); uploads in parts need nothing.
- An import with refused rows holds as before by default. To let imports go on without them, set
  `IMPORT_MAX_REFUSED_ROWS` (Helm `config.imports.maxRefusedRows`), or send `maxRefusedRows` with
  each import. An import's `summary` gains `refused`; preview rows gain `at` and, refused, `fix`;
  the preview answers `nextAfter`.
- The transfer workers' memory limit is 8 GiB (request 2 GiB), was 4 GiB (1 GiB): an import
  reconciled in memory holds a filter of what it has seen (about 250 MB for a 4 GB file). Make room
  on the nodes the transfer lane runs on (k8s `versioning-worker/transfer.yaml`, Helm
  `versioningWorker.transfer.resources`).
- **Draft retention is on by default.** In the first sweeps after the upgrade, every draft merged or
  abandoned more than 30 days ago loses its changes; each keeps its record. To keep them, set
  `GRAPHVER_DRAFT_RETENTION_DAYS=0` before upgrading (or a longer window), or set **Keep closed
  drafts' changes for** in Admin → Versioned graphs → Settings → Drafts & history right after.
  Migration `20261111_1000_gv_draft_prune` adds `platform_settings.gv_draft_retention_days` and
  `branches.pruned_at` / `prune_finished_at` (nullable, no rewrite). A separate `GRAPHVER_DB_URL`
  gets the branch columns at start-up.
- A failed import can be resumed or queued again, and a finished one's row preview read, for 3
  days after it ends, where it was 7. Set `IMPORT_STAGING_GC_DAYS=7` to keep the old window.
- For multi-gigabyte imports, set `OBJECT_STORE_BACKEND` to `s3` or a shared volume: the default
  database store writes each upload into the management database — for NDJSON or CSV about a
  quarter of its size as rows and as much again as WAL, the whole of it for a file that doesn't
  compress.

### Known limitations

- A review's `pullRequired` counts only people's commits. Whether automation touched the draft is
  found when it merges, and the refusal says so (`reason: overlap`). A draft's freshness checks this
  on every poll, for drafts of up to 10,000 changes.
- **Versioned graphs are tested end to end up to 1,000,000 nodes and 2,000,000 edges**, in every
  read mode. At 5,000,000 nodes and 5,000,000 edges, measured in CI, the import took 7.6 times as
  long as at 1M and its memory grew to 1,335 MB. The publish took 23 times as long, and held the
  graph's publish lock for 3 h 22 min.
  `docs/versioning/09-scale-limits-and-roadmap.md` §2 has the measurements. Its §10, "Further work
  found by the scale runs", has the leads and what done looks like, for these and for:
  - event-loop lag in the worker's jobs;
  - a publish of up to 200,000 changes held whole;
  - the read modes at 5M;
  - hundreds of concurrent users: the builds below, and a load test over HTTP;
  - the lineage-summary items left to the aggregation job.
- **A build beside the serving key didn't land under 200 concurrent readers**, measured in CI on a
  1M + 2M graph:
  - The copy took 76 to 88 s, and the projector's socket gives up after 75 s. The build was dropped
    and the change written in place, so readers saw it land part by part, as Update in place shows
    it.
  - A seed from Postgres didn't land within an hour.
  - No read failed. Any copy longer than 75 s fails the same way, under load or for a larger graph.
  - A later run at the same size and load (43967953534) didn't hit it: the copy took about 32 s,
    and switch when ready landed by a switch.
  - `docs/versioning/09-scale-limits-and-roadmap.md` §10, item 6, has where to start.

---

## [Unreleased] — API keys and service accounts publish and import where their roles say

Integrations using API keys and service accounts were refused when they published graph changes or
imported versioned graphs, even with the roles they had been given. Keys now follow the account's
Publisher role on every route a connector needs. The app also shows where a key or account can
publish data, and why a refusal happened.

### Added

- **Keys sync a snapshot** into the published version (`POST …/versioning/graphs/{id}/sync`) where
  their account is a Publisher. Bulk ingest into a graph that already holds data has always
  answered "use sync", and sync refused every key, which left no way to refresh a versioned graph
  by API. The sync safety overrides (`force`, `allowMassDelete`) stay a workspace admin's.
- **Keys set up the graph they import into**, with what a person needs for each (manage):
  - turn version control on (`POST …/graph/bootstrap`) and resume it (`…/bootstrap/retry`);
  - make a data source's graph (`POST …/versioning/graphs`);
  - open a draft by data source (`POST …/versioning/resolve`).
  A key limited to some data sources sets up only those. Deciding a paused bootstrap's duplicates,
  and abandoning it, stay a person's.
- **`publishData`** on a key's effective access (detail, preview, and `/options` for its owner):
  data write, where the key's owner holds Publisher.
- **`GET /api-keys/self` returns `effectiveAccess`**, so an integration can see what its key can do
  before meeting a 403.
- **A service account's roles say whether it publishes data** (`publishesData`). Its page marks
  them, and says when its keys can publish data nowhere.
- **Every role picker marks the roles that publish data**: giving a service account a role,
  adding a member, and asking for access. The role options carry `publishesData`.
- **Permissions → Roles lists roles that change data but can't publish it.** These are roles with
  `manage` and without publish, such as Workspace member or a custom role made before publish
  existed. An admin can add publish to one, after the usual impact preview. Nothing changes on
  its own.

### Changed

- **Data engineer's and Workspace member's descriptions say who publishes.**
  - Data engineer publishes versioned data sources by default. It has carried
    `workspace:datasource:publish` since that permission was added, and the description now
    says so.
  - Workspace member changes data sources through drafts, and publishing them needs Publisher or
    Data engineer.
  - Migration `20261109_1200_publish_words` updates a description only where it is still the
    seeded one. No permission changes.
- **RBAC → Who publishes data** is one table of who publishes: per role, for people, service
  accounts and API keys. The user, admin, integration and connector guides point to it.
- **"Publish" on a key now says "Publish views".** The switch, the key's chip, its summary and the
  access matrix only ever covered views. The matrix shows **Publishes views** and **Publishes data**
  separately, and notes where a key changes data but can't publish it.
- **The key wizard** says, beside the data levels, in which workspaces a data-writing key will
  import into drafts but can't publish. The data-writing preset is now **Import and publish data
  (connectors)**.
- **`403 publish_required` to a key** says that the key's account, not the key, needs the Workspace
  publisher role.
- **Publishing a draft you don't own** is refused with `hint: merge_request`: open a merge request
  on it, and anyone who may publish there can merge it.
- **Impact previews** now compute what someone gains or loses with the same rules as their claims:
  - a service account's own roles only, and only what it may hold;
  - no workspace permission from a global binding;
  - everything `workspace:admin` implies.

### Fixed

- **A refused publish no longer commits the draft's staged edits under the refused caller's name.**
  The right to publish is now checked before the edits are folded.
- **Inviting someone as Data engineer into a workspace** was refused as "global". Without a
  workspace, it made a global binding that granted nothing. Any role made only of workspace
  permissions is now invited into a workspace.
- **An SSO mapping of a workspace-only role to the whole platform** is refused. It would have
  granted nothing.
- **A service account can no longer be left holding a role it can't use.**
  - Editing a role it holds so that the role administers a workspace or lets people in is refused
    (`409 role_held_by_service_accounts`).
  - Keeping such a role when it ends is refused.
  - A role that also carries platform permissions is refused with a reason that says so.
- **Adding a service account as a member** no longer carries over a role picked for a person that
  the account can't hold.
- **The role editor warns** when a custom role mixes platform and workspace permissions. A single
  grant never gives both.

### Upgrading

- People and service accounts on **Workspace member**, or on custom roles created before
  `workspace:datasource:publish` existed, can import into drafts but can't publish. Give the
  accounts that should publish the **Workspace publisher** role, or add publish to a role under
  **Permissions → Roles**.
- Regenerated the reviewed API key surface (`backend/tests/fixtures/api_key_surface.txt`) and
  `docs/security/endpoints.md`: five routes open to keys.

---

## [Unreleased] — Business view: every draft action, plain words for readers, a new view switch and Minimal rows

Business users can now do everything in a draft without switching to Technical. Readers get plain
words and a way to see what a view is for. The Business / Technical switch is redesigned, and a new
**Minimal** density fits about three times as many rows on screen.

### Added

- **Minimal density** (**Display → Density**, both views): each entity on one line. Rows are 26 px
  (30 px for top-level entities), with the icon without its tile, the Technical view's identifier
  inline after the name, and display-rule chips as coloured dots. Every mark a row carries stays.
- **More** (`⋯`) **in the Business view** gains:
  - **Changes & history…**: a draft's changes, or the published history, its reviews and data
    health;
  - **Your drafts…**, on Published;
  - **Entities with no parent…**, in a draft;
  - a **File** group: **Import…**, **Export view…**, **Export data…**, **Update this view from a
    file…** and **Save layers as a template…**.
- **Reverse direction** in a relationship's panel, beside **Delete**, for lineage links you can
  edit, in both views.
- **A view's description** shows under its title. People who can't edit get **About**, which leads
  with what the view is for.

### Changed

- **The Business / Technical switch** is a two-choice control:
  - a sliding thumb tinted by the view, emerald for Business and amber for Technical;
  - arrow keys and Home/End, and a focus ring;
  - the shortcut on each choice, and a tooltip on what each view keeps;
  - labels that meet contrast in light and dark.
- **Business drafts** keep **Connect** on the toolbar.
- **Graph canvas cards**: **Trace Upstream** and **Trace Downstream** now work. **More** opens the
  right-click menu (Technical). **Pin**, which did nothing, is gone. **Add inside** shows only to
  editors in a draft.
- **The Business Display menu** says **How many lines** for Edge Density, with plain choices and no
  budget slider. It keeps **Lineage colours** and **Missing-link alerts**, and a switch that is on
  stays on screen.
- **Status chips** state facts to people who can't edit, without telling them to change the view.
- **Business sync chips** say **Up to date**, **Updating…** or **May be out of date**, without
  database names or revision ids.
- **Reading first**: the dashboard leads Business readers to browse views. The empty Explorer and an
  empty model offer building only to people who can build.

### Fixed

- **Renaming in place** in the Business view changed a name the row doesn't show. Double-click now
  edits the name the row shows, the business label. The same fix applies to Hierarchy views, in both
  views.
- **Hierarchy views** showed a placeholder "Physical Fabric" header and a fixed "Flow: Left →
  Right".

### Known limitations

- **Minimal rows**:
  - they leave out the type badge, and **Show entity type badge** says so;
  - a placed row's name and its path share one line.
- **Paste** is still not offered on the Context View, in either view.
- **Business view audit**, still open, most important first:
  1. The same entity can show different names in the Lens, the canvas command palette and the rows.
  2. The Business details panel can show a URN tile, and raw property keys and JSON.
  3. Read-only panels open with an amber "change in a draft" warning, even for people who can't
     edit.
  4. Keyboard and screen-reader gaps:
     - the intro tip's tab order, and Esc;
     - the roles and arrow keys of the layer `⋯` menu;
     - focus in the Display popover;
     - an unlabelled layer column.
  5. Muted text and the Business green fall short of WCAG AA contrast.
  6. The intro tip shows on the first page loaded, and doesn't mention **More**.
  7. The Business view doesn't yet reach:
     - the trace dock's Performance tab;
     - the search panel's options.
  8. Mixed words:
     - "Business View" and "Business view";
     - four names for Focus Lens;
     - "Data Sources / Data Consumers" for lineage direction.
  9. The workspace link opens on Data Sources, not Views, and error states offer no way forward.
  10. The rest are smaller: menu styles, the selection bar's offset, what double-click does, small
     copy, and docs drift.

### Upgrading

- **Nothing to do.** **Display → Density** gains **Minimal**, and existing choices are kept.

---

## [Unreleased] — Business and Technical views: a simpler workspace for readers

The **Business** / **Technical** switch in the top bar now sets how much the app shows, not only
how entities are named. **Business** keeps to the essentials for people who read lineage rather
than build it; **Technical** is the full toolset, as before. Business stays the default. See
*Business or Technical view* in Key Concepts.

### Added

- **More** (`⋯`) in a Context View's header, in the Business view: **Select several**,
  **Properties & display rules**, **Export view…**, **Export data…**, and **Show every tool**,
  which switches to the Technical view.
- **A first-run note** by the switch, once per browser, in the Business view: what it keeps and
  how to reach every tool. It goes when dismissed or when the view is switched.
- **Details on demand.** In the Business view a click picks an entity out, and its details open
  when asked for: **Details** in the selection bar, `Enter`, or **View & Edit**. On a Graph canvas
  **Open details** sits above the selected card; in a Hierarchy view, at the end of its row. Once
  open, the details follow the selection, in either view.
- **Entity details** under Preferences: whether a click opens an entity's details, for each view —
  off for Business, on for Technical.
- **A resizable details panel.** Drag its left edge, or step it from the keyboard; the entity,
  relationship and orphans panels all keep the width, and the canvas keeps at least 480 px.
- **At a glance**, the first section of an entity's details in the Business view: the view's tags
  on it, its description, and tiles for its ID (with a copy button), what sits inside it, its
  layer and source, and the properties its type features, such as an owner.
- **Customize** in the details panel: show, hide and reorder sections for the view you're in, and
  choose the featured properties for each entity type. **Reset** puts them back.
- **Display rules that colour and frame.** Besides its chip, a rule can colour the cards it matches
  (**Colour the card**) and draw a frame round them (**Solid** or **Dashed**), and can leave its
  chip off. The rule editor's **Appearance** shows a card as it will look, and the rule list says
  what each rule paints. Chips still stack; where two rules colour or frame one card, the one
  higher in the list wins. In Context View rows and on Graph and Hierarchy cards.
- **Blue** and **slate** rule colours, for a status read at a glance — "starting points blue, the
  rest grey" is a recipe in Display Rules.
- **Edit many entities at once.** Select several on a Context View and choose **Edit N…** in the
  selection bar: a panel says how many you hold, of which types, and what they share — each
  property **Same**, or **Mixed** with how many have it. Set a description or a property for all of
  them, remove a property from all, or add one to all, then **Stage for N**. Each entity's change is
  staged as its own edit, so an earlier edit of it is kept and Review & Save sends them as one
  batch. **Undo** takes the whole edit back. Outside a draft the bar says **Details**, and the
  panel compares them read-only.
- **Lines that point back**, in a Context View: **Display → Highlight lines that point back** draws a
  line whose source sits in a layer to the right of its target in an alert colour (**Red**,
  **Amber** or **Magenta**). Its hover card says **Points back**, and **Flows** counts them in the
  same colour. Off by default, in both views.
- **A layer's own properties.** A Context View's layer can carry properties — an owner, a purpose,
  an SLA. A tag icon and a number after its name say it has some, and hovering the name opens the
  layer's card: its name and description in full, and its properties, formatted. They are part of
  the View, so drafts, versions and view files keep them.
- **Layer settings**, in a panel of its own: **Layer settings…** in a layer's menu opens its
  essentials (name, description, colour, icon), then its **Custom properties**, then, under
  **More**, **Show unassigned entities** and **Delete layer**. **Stage changes** keeps only the
  fields changed in the panel, for Review & Save. Outside a draft it is **Layer details…**,
  read-only, with **Start editing**.
- API: a display rule carries an optional `style` — `{"chip": bool, "fill": bool, "frame":
  "solid" | "dashed"}`. `PUT /api/v1/views/{view_id}/library/rules/{rule_id}`, library files and
  `view-library.v1.json` accept it; any other `frame` is a `422`.
- API: a layer in `referenceLayout.layers` may carry `properties`, an object kept as written —
  through a draft's merge on publish, view files and versions.

### Changed

- **The Business view shows fewer tools.** What it tucks away stays reachable:
  - the canvas header keeps **Lineage**, **Display**, **Focus Lens**, **Trace Lineage** and
    **Edit**; **Select**, **Properties** and **Import / Export** move under **More**, and trace
    history is the Technical view's;
  - the branch switcher shows only in a draft; search's **Look in** and **Match** menus show once
    a search uses them;
  - **Display** keeps the canvas settings and **Edge Density**; how lines move, their arrows and
    markers, and **Advanced** are the Technical view's;
  - the view's header leaves out **Versions**, **Export**, **Reviews**, the type count, usage, and
    the template-update and subsets chips; a request waiting on the view still shows;
  - an entity's menu leaves out **Copy URN** and **Narrow to this…**; the trace bar keeps its
    directions and **Exit**; the Graph canvas leaves out **LOD**, the **Explore** chip, its
    layout direction and **Edge Details**;
  - **Selecting**, **Connect**, an open Property Manager and open **Edge Details** stay on screen
    while they are on;
  - **Data loads** and **Flows** start minimized, until you open or minimize them yourself.
- **The details panel in the Business view** opens on **At a glance**, then **Properties**,
  **Classifications** and **Lineage**. The identifier block, raw details, placement, history,
  **Copy URN** and the **JSON** tab are the Technical view's, and **Customize** brings any back.
- **View & Edit** and `Enter` open an entity's details without deselecting it when it was already
  the selection.
- **A Context View's layer headers in the Business view** keep to the layer itself: its name,
  count and sort. **⋯** opens the layer's menu, which now also holds **Add entity**, **New group**
  and **Build a lot at once**; opened from the keyboard, the menu takes the focus and gives it back.
  The Technical view keeps them on the header.
- The switch, its tip and the command palette say what each view now does.

### Known limitations

- Lines that point back follow each relationship's stored direction, as the arrowheads do. A type
  stored from reader to read — `CONSUMES` in the demo data — points back whenever the reader sits to
  the right of what it reads. A line standing for flows both ways, and a line inside one layer, are
  never marked; a trace keeps its own colours. The Graph canvas doesn't mark them.
- A layer's properties are listed in the order they were added, until a version of the view is
  restored: a version keeps them in alphabetical order, and so lists them after a restore.

### Upgrading

- Nothing to do. People who never chose a view are in the Business view, as before, and now see
  fewer tools. **Show every tool**, the switch or `⌘/` / `Ctrl-/` brings them back, and the choice
  is kept.

---

## [Unreleased] — A connector sends a multi-gigabyte file, and its import publishes itself

### Added

- **An import can publish itself:** `autoPublish=true` on `POST …/imports` or on
  `…/imports/uploads/{id}/complete`.
  - Once the import has applied every row, its draft goes to a publish job, the same one a large
    manual publish takes, and the file's deltas land on the published graph.
  - The import's `summary.publish` says how it went:
    - `queued`, with the publish job's `jobId`;
    - `unchanged`: nothing changed, and the empty draft was closed;
    - `skipped`, with a `reason`: rows were refused, or the published graph moved during the
      import (`not_up_to_date`). The draft then waits for review.
  - It needs publish (for an API key, its owner's), a data source whose policy lets people merge
    their own changes, and a draft of the import's own. All three are checked before anything is
    stored, and publish again when the publish job runs.
- **API keys publish and merge** where the person or service account they belong to holds
  publish: `POST …/branches/{id}/publish` and `POST …/merge-requests/{id}/merge`. That is the rule
  that already let a key write the published graph directly (bulk ingest). Elsewhere a key gets
  `403 publish_required`. A fork's review, revert, restore and sync stay closed to keys.
- **A resumable upload says when it expires** (`expiresAt`, 24 hours after it was started).
- **[Building a Connector](docs/CONNECTOR_GUIDE.md), rewritten.** It covers keys and roles, finding
  ids, every column, sending gigabyte files, the upload protocol, publishing, the job's fields,
  errors and retries, idempotency, one table of every limit, sizing measured at 500 MB, curl and
  Python walkthroughs, and troubleshooting.
- **The reference connector sends large files:**
  - it streams from disk, 4 resumable parts at a time, in 40 MB of memory, honouring
    `Retry-After`;
  - it resumes a run that stopped, from a state file keyed on the file's sha256;
  - with `--publish`, it follows the import and then its publish;
  - it sends an existing file with `--file`.

### Changed

- **A delete of what isn't in the graph is done already.** Whether it was deleted before (a delta
  sent again) or was never there, the row is `unchanged`, with the note "nothing to delete", and
  the dry run counts such rows in a hint. Before, the row was refused ("delete target not found"),
  so a re-sent delta could never publish itself. A mistyped name in a delete row now gets a note,
  not a refusal.
- **A read-only API key can dry-run an import** (`POST …/imports/validate`, which writes nothing),
  as the docs already said.

### Fixed

- **Completing an upload twice, or at once from two clients, started two imports.** An upload is
  now imported once, and a completion that broke off before its import was queued is queued by the
  next completion. Before, that upload stayed tied to a failed job.
- **A part sent after its upload was completed replaced what the import was reading.** It is now
  refused with `409`.
- **A file with CR-only line endings, or a CSV quote left open, read the rest of the file into the
  worker's memory.** A multi-gigabyte one ran the worker out of memory, the next too, and failed
  only after three takeovers. A line or quoted record longer than 16 MB now fails the import at
  once, naming the line.

### Upgrading

- `tests/fixtures/api_key_surface.txt` and `docs/security/endpoints.md` list the two routes keys
  may now call (publish, and merge a draft's merge request), and the dry run as read-only.
- **Size Postgres for gigabyte imports.** An import writes far more into Postgres than its file
  holds: a 501 MB NDJSON file of short rows took 16.7 GB. That was the graph, kept as both the
  draft's and the published copy (about 26 times the file), plus the staged rows (about 7 times,
  kept 7 days). See [Building a Connector → Large files](docs/CONNECTOR_GUIDE.md).

### Known limitations

- **An import that publishes itself needs the published graph not to move while it runs.** One
  that fell behind is kept for review. Bringing a draft of millions of changes up to date reads them
  all at once, so for a large file the answer is to import it again.
- **A worker that stops between an import's finish and its publish job** leaves `summary.publish`
  missing. Publish the draft then; the reference connector does.

---

## [Unreleased] — See the graph as it was at any revision, and compare any two (preview)

The screens of the revision history viewer, behind the preview switch **Revision history viewer:
the graph as it was** (`revisionViewerEnabled`), which ships off. The history itself now lists
every revision, for everyone.

### Added

- **Open the graph as it was at any revision.** In **Reviews → History**, a revision's **⋯** menu
  → **Open on canvas**.
  - The canvas shows the published graph as it was then, read-only.
  - A banner says when that was, which revision it is, who made it, and how much has changed
    since. It says *Opening…* until the graph is ready, and *Rewinding 12,400 changes…* while a
    long one draws.
  - **Back to Published**, or **Esc**, returns to the graph as it is now.
  - The menu says before you choose whether a revision can be opened.
  - Exporting while a revision is open exports the graph as it was.
- **A link to the graph as it was.** The address carries the revision (`?rev=128`), and **Copy
  link** on a revision copies one. Either opens that revision for anyone who can read the data
  source.
- **Go to any month.** **Months** shows a year at a time, each month shaded by how many revisions it
  saw, and a month opens to its days. From the end of any month or day you can open the graph as it
  was, compare it with now, or bring the list to it.
- **Compare two revisions.** Choose **Compare with now**, or **Compare with…** and then the other
  revision. You see:
  - how much was added, modified and removed, over how many revisions and by whom;
  - which types changed most;
  - every change, a page at a time.

  **Highlight on canvas** rings the changes on the graph.
- **A revision too far back to draw** (more than 100,000 changes since) opens as its comparison
  with now instead, with **Export as it was then**.

### Changed

- **The history lists every revision.** It used to stop at 500. It now loads older revisions as you
  scroll, newest first, grouped by month and day in your time zone, with the month you're reading
  pinned at the top. Only the rows on screen are drawn, so years of history scroll as smoothly as a
  week's.
- With the preview on, the **Commits** tab is called **History**.

### Known limitations

- **At a past revision**, search, traces, Narrow, display rules and subset views are off, because
  they read the graph as it is now. The layout and the ontology are today's.
- **Publishing while a past revision is open** makes the canvas read that revision again: the same
  past data, fetched twice.

---

## [Unreleased] — The published graph as it was at any past revision (API, preview)

The server side of the revision history viewer. A graph read can name a past revision of a data
source's published graph and get the graph as it was then, read-only. It is a preview behind
**Revision history viewer: the graph as it was** (`revisionViewerEnabled`), which ships off; the
screens that open a revision and compare two come next.

### Added

- **`?asOfSeq=K` on the `/{ws_id}/graph` reads.** The nodes, edges, children, ancestors, degrees,
  rollups, the canvas's batched open and expand, and layer assignment answer as the graph was at
  revision K.
  - It costs what changed since K, never the graph: the published graph's store, with the
    entities changed since put back as they were then, told apart from their content hashes and
    loaded only for the page a read serves. No copy of the graph is made, in FalkorDB or anywhere.
  - Opening the same revision again after the graph moved on adds what changed since, rather
    than starting over.
  - Its answers are cached per revision, apart from the graph as it is now.
  - Edge ends are named by urn, as the graph store names them, also where an imported node's id
    is not its urn. A draft's read undoes main's later changes the same way.
- **What a revision can't answer, it refuses.**
  - A write, or a read that plans one, answers 409 `revision_read_only`.
  - Search, traces, Narrow, subset-view layers, metadata and statistics read the graph as it is
    now, so they answer 501 `revision_unsupported`. So does any graph route added later, until it
    is checked and listed.
  - A rollup under containment that moved since the revision says it may be stale
    (`staleReason: "revision_structure_moved"`).
- **A revision too far back is refused, not drawn.** More than `GRAPHVER_REVISION_REWIND_MAX`
  (100,000) entities changed since: 409 `revision_too_far`, with how many changed. Its change list,
  a comparison and an export still reach it.
- **`GET …/versioning/graphs/{gid}/revisions/{seq}`**: one revision's commit and what opening it
  takes, before anything is drawn — how many entities changed since, and whether it can be opened
  (`openable`; `reason` `too_far` or `fork`).
- **The preview switch** `revisionViewerEnabled` (Admin → Features → Experimental). Off, a request
  that names a revision answers 403 `feature_disabled`, and one that names none is unaffected. It
  needs Version control, and a reader of the data source itself: a view's share link reaches the
  graph as it is now, not its history.

### Fixed

- **A draft still open while someone publishes a large change no longer stalls.** Its next read
  put back everything published since it branched off, loading each changed entity's value twice:
  after an import of 100,000 entities, 200,000 values, in the web process, for every draft still
  open. It now tells what changed from content hashes, as a past revision does, and loads only
  what a read shows.

### Upgrading

- Nothing to do: the switch ships off. Turn it on once the web app that ships with it is deployed.
  Each revision open in a web process holds about 1.2 KB per entity changed since it, in the same
  cache as drafts' and forks' reads (`GRAPHVER_OVERLAY_CACHE_ENTRIES`).

### Known limitations

- **Forks and drafts have no past revisions to open yet**, nor do data sources without version
  control: 501 `revision_unsupported`, with `reason` saying which.
- **At a past revision, layout, layers, display rules and the ontology are today's.**

---

## [Unreleased] — A 100,000-change draft opens: every screen lists changes a page at a time

The screens side of change lists. After an import of 100,000 entities into a draft, the canvas,
the Changes tab, the review drawer, the publish dialog and the incoming-changes sheet each hung
or downloaded tens of megabytes; they now show the changes a page at a time, with counts that
arrive at once.

### Changed

- **Changes lists every change, a page at a time.** A draft past 20,000 changes was counted and
  then "too many to list here". The Changes tab, a revision's drill-down in Commits, a review's
  **Files changed** and "here's what came in" after a pull now list it:
  - **Entities**, **Relationships** and **Structure**, each with its count;
  - **Added**, **Modified** and **Removed** to narrow it, and a type;
  - a search by name, urn or type;
  - more rows load as you scroll;
  - expand a row to compare its values before and after, fetched for that row alone.
- **The publish dialog counts the draft**, where it downloaded the draft's whole diff to show three
  numbers.
- **Smaller lists draw a page at a time too.** A status group in a list under 20,000 changes shows
  its first 200 rows, then **Show more**.
- **Field-by-field comparison waits until a row is opened**, where it ran for every modified entity
  before the list could draw.

### Fixed

- **The canvas of a draft holding a large import stays responsive.**
  - Each node and row on the canvas built its own map of every change in the draft: at 100,000
    changes and a few hundred rows, tens of millions of steps and gigabytes held. They now share
    one.
  - A draft past 20,000 changes is ringed from a compact list of its changes, about 70 bytes each,
    where the whole diff was tens of megabytes. It names an imported node, and the ends of its
    links, by urn, as the canvas does.
  - A View that lists its own entities loaded every entity the draft created at its top level, a
    thousand requests for 100,000 of them. It now loads the first 200, and the bar's **+N new** chip
    says how many more there are and opens **Changes**.
- **Restoring a large deleted subtree takes linear time**, where every restored entity scanned
  every change.

### Upgrading

- Nothing to do. `GET …/branches/{bid}/diff-vs-main` (either mode) and `…/diff-window` now answer
  409 `too_large_for_tree` past `GRAPHVER_DIFF_TREE_MAX_CHANGES` (20,000): a script reading a draft
  or a window that large reads its change list instead (`…/graphs/{gid}/diff/*`).

### Known limitations

- **No ghosts on the canvas past 20,000 changes.** A draft that large shows no ghosts for the
  entities it removed; **Changes** lists them.
- **In a View that lists its own entities**, only the first 200 new top-level entities of a draft
  are drawn.

---

## [Unreleased] — Change lists at any size: a draft's changes, a revision's, two revisions compared (API)

The first part of browsing the graph's history: lists of what changed that open at any size, and
guards that stop a large change being read whole in a web process. A 100,000-entity import made
the canvas, the review drawer and the History drill-down hang; this change fixes the server side of
that, and the screens move onto the new lists in the next one.

### Added

- **Change lists** (`GET /api/v1/{ws}/versioning/graphs/{gid}/diff/summary`, `/diff/entries`,
  `/diff/entries/{entityId}` and `/diff/index`). A list is either a draft's changes against main
  where it branched off (`branchId`), or main's between two revisions (`fromSeq`, `toSeq`): one
  revision, two compared, or what came in since one. It is classified once from content hashes,
  without reading a payload, and kept for its pages:
  - the summary counts entities, relationships and structure, by status and by type; for two
    revisions it also names them and the people who made the changes between;
  - the list pages in a fixed order (entities, relationships, structure; by type, then name),
    narrowed by kind, status, type and text, and names an edge's ends;
  - one entity's before and after is two point reads;
  - the index gives the canvas every change at about 70 bytes each instead of a payload, naming
    nodes and edge ends by urn where an entity id is not one (an imported node's).

  Past `GRAPHVER_CHANGE_LIST_MAX` (250,000) changes a list is counted, not listed.
- **The history calendar** (`GET …/graphs/{gid}/history/months`): main's revisions by month and
  day in the reader's time zone. A month's last revision is the graph as it was at its end.
- API keys can read both, as they read the commit log.

### Fixed

- **A draft that created thousands of entities lists them a page at a time.** Every listing it
  touched (the top level, a container's children, a type's feed) served every created node on its
  first page and loaded each one's value: the canvas asked for 200 roots of a draft holding a
  100,000-entity import and got 100,200. The first page now holds at most a page of them, in name
  order, and the rest follow main's last page. Forks read the same way. A plain listing or search
  pages through them first, then main's rows at offsets moved by how many there are: each page a
  slice of one order, and none of them dropped past the first page.
- **Loading a draft's created entities by name no longer scans the draft.** Each batch of 100 names
  was tested against every node the draft created, with the batch's set built again for each one:
  at 100,000 created nodes, ten million inserts a batch.
- **A large revision's drill-down no longer reads it whole.** Opening a revision that wrote more
  than 20,000 entities (`GRAPHVER_DIFF_TREE_MAX_CHANGES`) in History, such as the publish of a large
  import, loaded every payload it wrote at both ends in the web process. It is now counted by type
  from the revision's change list, as a large draft is.
- **A large draft's review no longer merges inside the request to show its diff.** Its summary,
  which every row of the review inbox asks for, is counted from the draft's change list, and its
  itemised diff answers 409 `too_large_for_tree`, as the tree's children already did. A fork's
  review is unchanged.
- **Pull latest counts what came in from content hashes**, instead of loading every payload at both
  ends just to count them.
- **Restoring over a large change says how large.** Past 200,000 touched entities the restore
  dialog's preview is approximate, but the route dropped `approximate` and `touchedEstimate`, so the
  dialog said nothing would change.

### Upgrading

- Nothing to do. Three settings tune it: `GRAPHVER_CHANGE_LIST_MAX`,
  `GRAPHVER_CHANGE_INDEX_CACHE_ENTRIES` and `GRAPHVER_CHANGE_INDEX_STATEMENT_TIMEOUT_MS`
  (`docs/CONFIGURATION.md`).

### Known limitations

- The Changes tab, the review drawer, the publish dialogs, the incoming-changes sheet and the
  canvas's highlights still read the old diffs. They move onto change lists in the next change.
- Two revisions more than `GRAPHVER_CHANGE_LIST_MAX` changes apart are counted from what each
  revision recorded of itself: no split by kind, and an upper bound across more than one revision.
- A fork's review is still merged inside the request at any size.

---

## [Unreleased] — An offline edit is reconciled, never silently lost

### Changed

- **An export edited offline merges with what changed since.** Each row an export writes carries
  `baseVersion`, the version it was exported at. When that entity has changed before the file is
  imported:
  - only the cells the file changed apply;
  - a cell both sides changed refuses the row, naming the field: *"changed since you exported it:
    description"*;
  - tags merge as a set;
  - a stale `_op=delete` is refused.

  Before, the file's old values overwrote every change made since, on every row in it. A row with
  no `baseVersion`, such as a script's, still sets what it carries.
- **Two rows that name one node or edge and say different things:** the second is refused with
  "row N of this file already names this node". Before, the last silently won. Two rows that say
  the same thing are fine.
- **An exported edge row whose source, target or type was changed is refused.** Before, it was
  added as a second edge and the old one stayed. To re-point an edge, delete its row and add a new
  one.
- **A urn or identifier cell edited on an existing row is reported on that row.** It isn't
  applied, because an import never changes a node's urn. Before, it was dropped in silence. A urn
  that names another node refuses the row.
- **The import preview shows a note on rows that applied,** not only the reason a row was refused.
- **The dry run says when new nodes are named by urns they won't carry,** and how to keep your own
  id in a property.

### Known limitations

- ~~A file sent again after its `_op=delete` rows applied refuses them ("delete target not
  found").~~ Since changed: such a delete is done already (the entry above).
- A row whose `baseVersion` this graph doesn't hold (another graph's export) sets what it carries.

---

## [Unreleased] — A connector-ready import and export contract

### Added

- **The record format is a published contract (v1).** `import_export/contract.py` declares every
  column of an import or export file, and its JSON Schema is committed at
  `backend/common/schema/import-record.v1.json`. `GET …/versioning/graphs/{graphId}/imports/schema`
  serves it narrowed to a data source: its entity and edge types as enums, and its properties
  typed. It answers with an `ETag` and `X-Schema-Version`. Version 1 only gains columns.
- **A dry run:** `POST …/imports/validate`, with the file as the body. It reads a file exactly as an
  import would and writes nothing, with no draft and no job. It says what each row would do, the id
  a new node would take, why a row would be refused, and which columns the format doesn't know
  (usually a typo). It takes up to 8 MiB and one window of rows.
- **[Building a Connector](docs/CONNECTOR_GUIDE.md)** covers the format, pointers, deltas vs
  snapshots, sending large files, retries, the dry run and publishing. A reference connector ships
  in `docs/examples/connector/` and is tested against the contract.
- **API keys can call** the schema and the dry run.

### Changed

- **The import template is built from the data source's ontology.** It has every column a file can
  carry, a worked row of each entity type and an edge of each relationship type, and an Excel
  Columns sheet explaining each column. It no longer copies a few real rows from `main`: to edit
  real data, export it. The dialog offers Excel, CSV or NDJSON.
- **Template downloads carry the right media type** for Excel, JSON and TSV, and CSV/TSV start with
  a BOM, as exports do.

---

## [Unreleased] — The ids a file carries are pointers; importing it again changes nothing

### Changed

- **A file's urns and identifier values are pointers, not stored.** A row's `urn`, and its value
  of the data source's identifier property, find the node that carries one as its urn, or the node
  an earlier import made from it. A new node's id is a `urn:uuid:` v5 derived from its first pointer
  and the data source (at the root of the graph's fork lineage).
  - So the same file imported again creates nothing: in the same draft, a later draft, a fork, or
    after the graph is made again.
  - A free `urn:uuid:` a row brings is kept as the id, so an entity keeps its id from one
    environment to the next.
  - A deleted node a pointer names is brought back.
- **The identifier property is reserved:** it holds the node's urn. A matched row never writes its
  pointer over the node's own urn or identifier. Keep a team's own reference in any other property,
  and mark it "Match imports by this" to match on it.
- **A row whose urn and identifier value differ** is no longer refused: both point at its node,
  and the identifier value is a second name within that import. A row is refused only when the two
  point at two different entities.
- **Exports copied into another graph get new ids there.** An export's legacy urns become new ids
  in that graph, and `urn:uuid:` ids are kept.
- **A file's urn is not searchable** on the node it made, because it isn't stored.

### Fixed

- **Re-imports no longer quarantine edges named by the file's own id.** An import now remembers
  which node each row matched or made, so on a re-import, and in a later window, an edge that names
  its end by the file's own `entity_id`, or by a second name, still lands on it.
- **Placements of an import's new roots** are keyed by each node's stored urn. Before, a urn-less
  node was keyed `gv:<id>`.
- **A deleted node's free `urn:uuid:` brings it back** on import, instead of minting another node.
- **A view package's view, checked against its data's draft,** finds the nodes the data was imported
  as: its urns are remapped onto the derived ids automatically.

### Upgrading

- Nodes made by earlier imports keep their ids. A file that names them by urn still finds them,
  wherever the urn was stored.

### Known limitations

- A row that points by nothing but the file's own `entity_id` is created again on each import.
  Under `replace`, each run deletes the previous run's node.
- A "View only" import of a multi-view package against published data doesn't remap the package's
  urns; remap them on the Match step.

---

## [Unreleased] — One identity on every path that seeds a graph

### Changed

- **Bulk ingest names a node by its urn** when the row brings no id, and a node with no urn gets
  its id as its urn. A second row naming the same node is refused in `rejected`; before, it was
  stored as another node with the same urn.
- **An NDJSON sync names a new node by its urn,** not `sync:<urn>`. A node an earlier sync named
  that way is found by its urn and keeps its id.
- **A view package line with no id** gets a `urn:uuid:` derived from its place in the upload
  (before, `ent_<hash>`). If the line has no urn either, that id becomes its urn. A resumed seed
  derives the same id.

### Fixed

- **Writes to a data source without version control are refused properly.** `/graph/nodes/create`,
  `/graph/edges` and `/commands/batch` on such a source now answer `409 versioning_not_enabled`,
  as a save does. Before, `/graph/nodes/create` answered `500`, and the others a `200` that said
  they failed.
- **Enabling version control again on a key a projection wrote** sets each node's anchor to its new
  id. Before, an anchor an earlier graph left behind could make a later delete miss the node.

### Known limitations

- Nodes stored before this release keep their ids, including `sync:<urn>` and `ent_…`.
- A legacy node with no urn, enabled again from a projected key, keeps `gv:<id>` as its urn.
- Detach, release and drift sync are still design only ([14 · Lifecycle](docs/versioning/14-graph-lifecycle-v2.md)).

---

## [Unreleased] — Every new id is a standard UUID

### Changed

- **New nodes and edges are named `urn:uuid:<UUIDv7>`** ([RFC 9562](https://www.rfc-editor.org/rfc/rfc9562)),
  on every path that names one:
  - canvas saves, `/graph/nodes/create`, `/graph/edges` and `/commands/batch`;
  - a draft's `…/changes`;
  - imports;
  - bulk-ingest and sync rows that bring no id.

  A node's id, urn and identifier property stay one value. An id no longer says anything about
  type or origin, so it never goes stale. Before, ids came in many shapes:
  `urn:synodic:<source>:<type>:<hex>` for nodes, and `ent_<ulid>`, `edge-<hex>` or
  `contains-<parent>-<child>` for edges. Ids derived from a source keep their form: provider urns,
  `sync:<urn>`, bootstrap edges and package seeds.
- **A save retried with its `Idempotency-Key`** still names the same entities, now with UUIDv5s
  derived from its key.
- **`/graph/edges` with an `idempotencyKey`** names the edge with a UUIDv5 derived from the key,
  not with the key itself. Sent again, it answers with the edge it made. The key is the caller's
  on that branch.
- **Searching by part of a urn** no longer finds new nodes by their type or origin.
- **Placement rules by urn pattern** (`urn:synodic:*:dataset:*`) don't place new nodes; place by
  entity type. The rule editor says so.

### Added

- **`/graph/nodes/create` takes `idempotencyKey`.** Sent again, it answers with the node the first
  request created and writes nothing. This also works in `/commands/batch`.
- **[18 · Entity Identity](docs/versioning/18-identity.md),** the identity spec. It covers:
  - the id form;
  - how ids are minted, and which are kept;
  - sending a request again;
  - adding, changing and removing properties by import, export and the API, at any size.
- **A test that fails the build** when a write path mints an entity id other than through
  `versioning/ids.py`.

### Upgrading

- Nothing to migrate: existing ids stay valid as they are.
- Integrations that read a type or origin out of a urn must read `entityType` and the properties
  instead.

### Known limitations

- Existing entities keep the ids they have.

---

## [Unreleased] — What you import or create in a draft shows on its canvas, with one identity

### Fixed

- **Imported nodes and edges show on a draft's canvas.** An import keys new nodes by ids that
  aren't their urns, and a draft's reads named edge ends by those ids while every reader matches
  urns: a new child under an existing container was counted but never served, its parent read as
  empty, the child as a root, and lineage to it matched nothing — until publish. Reads now name
  every end by its node's urn, as the graph store does, for drafts, forks and their diffs.
- **Edits of imported nodes land.** The canvas names a node by its urn: a link to an imported node,
  a child under one or a move failed the whole save as dangling, a rename was "not on this draft",
  a delete did nothing yet said saved. A save now resolves a urn to the node carrying it, and
  answers in the names it was sent.
- **An import's placements go into its draft's copy of the view,** so a curated view shows the new
  roots on the draft, and Published is no longer changed before review.
- **A draft's reads follow its version.** An import job's commits bumped no cache, so a draft could
  be read as it was before for up to an hour.
- **The canvas refreshes after an import:** the draft's view is read again, provider caches are
  dropped and the canvas starts fresh.
- **A create never replaces what holds its id** (`409 entity_exists`), nor turns an edge into a
  node; an edge with one end is refused, never stored as a node.
- **Links made on the canvas survive until saved.** A drawn, bulk-linked, duplicated or reversed
  link is kept through a collapse and redrawn under its real id by the save; redo of a create draws
  it again; a reversed link is saved as a new edge the server names (never `…-reversed`); "Link
  to…" offers no deleted node. A save's problems and conflicts point at the change that caused them,
  new items included.
- **Restoring a deleted imported node brings that node back,** never a copy named by its id.
- **The view-package wizard:** an update's data places its new roots in the view's draft, and the
  staged view keeps them; the staged view no longer shows on whatever branch is open; "Open now"
  finds the new draft.

### Added

- **One identity per new node, the server's to decide.** An import keeps a row's urn (or its value
  of the data source's identifier property) when nothing holds it, brings back the deleted node
  that held it, else mints `urn:synodic:import:<type>:<id>` — the node's id, urn and identifier
  property alike. Re-importing a file updates what it created.
- **Team reconciliation keys and unique fields.** A field of an entity type can be marked "Match
  imports by this" and "Must be unique". Imports match rows, and edge ends (`source.<field>`,
  `target.<field>`), by the identifier property and those keys; a value several nodes carry refuses
  only that row. Unique fields are checked on import and at publish (`409 unique_violation`).
- An import file's edges can name a node the same file creates by the file's own `entity_id`.
- `/graph/changes` answers `versions`: every written entity's token, past the 500-entity cap.

### Changed

- `diff-vs-main?payloads=changes` entries carry `urn` (nodes) and `sourceUrn` / `targetUrn` (edges).
- Overlay edge lookups walk only the edges at the ends asked about.
- A save reconciles the canvas in one pass, however many items it created (it was quadratic), and
  the outline rail stages a paste in one pass as Build does. A block pasted into Build's grid
  fills its columns from tab-separated cells and adds rows up to 2,000, saying what it left out.

### Known limitations

- Nodes created by earlier imports keep their stored ids; reads and writes reach them by urn.
- Unique fields aren't checked on canvas saves; a duplicate typed by hand surfaces at publish. The
  publish check reads the keyed types' rows on `main` once.
- An import that uses team keys reads the draft's live nodes once.
- A package imported as a **new** view places what its own layout names; roots its data adds
  beside that layout go unplaced in a curated view until placed by hand.

---

## [Unreleased] — Hardening: security holes closed, steady under hundreds of readers, clearer refusals

### Security

- **A curated view with nothing placed in it holds nothing.** A search, count, membership check,
  export or explain in it — a share link's too — finds nothing. Before, no roots meant no limit,
  and it read the whole data source. A subset of such a base holds nothing either.
- **`GET /graph/nodes/{urn}/delete-impact` is gated as the delete it previews:** edit mode on and
  `workspace:datasource:manage`. It listed a subtree's values on `main` to any reader.
- **A share link's advanced search and explain are confined to its view,** as every rule route
  already was: names in them resolve inside the view.
- **The view feed's cursor is signed** with the platform key ring and good for its own layer
  only: no paging past the row cap, no made-up positions starting scans.
- **Admission on a workspace route keys on the data source the read gate checked.** A
  `connectionId` there selects nothing, and no longer takes a share of its own.
- **A failed layer assignment no longer sends the server's error text,** and the unmounted v2
  graph router carries the read gate.

### Changed

- **A request that only waits holds nothing.** Waiting on a scan another request moves on, or an
  answer another request or pod computes, it gives back its graph admission and returns its
  database connection to the pool. A burst of such waits used to shed every other graph read on
  that process, ordinary canvases included.
- **A subset view's layer answers its last complete page until the scan that replaces it
  completes** — past its reuse window too — never that scan's rows so far. A request moves the
  rescan on if it can, and never waits on another's turn at it.
- **Which labels keep raw properties — a scan of every node — is read once per data change,**
  shared across processes, and only when a scan starts.
- **With the cache's Redis down, everyone in a process asking the same shares one compute,** and
  a shed reaches every follower.
- **The browser retries the view feed, Narrow and the plan preview in place** on `429` or `503`,
  honouring `Retry-After`. A followed layer shed past its retries picks up again after the
  server says.
- **Refusals read in the server's words.** The chips and dialogs show the reason the server
  gave — someone else's edit, a switch that is off, a base that is gone. A refused edit reads the
  view again, so the next try has the hash stored now.
- **Undo of Follow again gives a subset its own layout back as it was,** rather than a fresh copy
  of its base: `PUT /views/{id}/search` takes `layers` with `layout: "own"`.
- **In a draft of a subset that follows its base, the layer menu offers no layer edit,** as its
  header doesn't.
- **An auto-updating list view whose switch is off says Updates paused.** The switch's admin text
  names what it gates: list views, their routes and their chip.
- **A subset whose base isn't available says who can restore it** and links to the Explorer's
  deleted views.
- **One refusal shape** on Narrow, list views, subset views and the view feed:
  `{"detail": {"reason", "message", …}}`. `not_a_subset` is `404` on the feed too, as on
  `GET /views/{id}/search`. The busy answer carries a `message`.
- **The OpenAPI entries of those routes** have summaries, and list each status they answer
  with.

### Added

- **Metrics:** `search_last_page_answers_total`, `search_raw_labels_total{answer}`,
  `graph_request_waits_total` and `graph_requests_waiting`,
  `graph_cache_unreachable_total{endpoint,outcome}` and `live_view_refresh_total{outcome,trigger}`,
  documented with `view_feed_answers_total` and suggested alerts in
  [Observability](/docs/observability).
- **Runbook:** [Subset views and Narrow under load](/docs/runbooks#subset-views-and-narrow-under-load).
- **Docs:** descriptions for the view-feed, Narrow-cache and view-feed fair-share settings in
  [Configuration](/docs/configuration); in the API guide, the refusal shape, every refusal of
  the subset and list routes, a retry loop and a safe edit with `ifDefinitionHash`.

### Known limitations

- **A share link still reads the whole data source through the browse routes** — node and edge
  reads, trace, metadata, canvas bootstrap, and Narrow from chosen entities — though search,
  counts, membership, export and subset feeds are confined. Confining those is the next change.
- **The feed lane is still per process** (`DEEP_SEARCH_VIEW_FEED_LANE`), and a viewer following a
  running scan still reads its rows and edges for itself. A request with a last page to show no
  longer waits, which removes most of that following.
- **Not load-tested here.** The changes are covered by tests that measure each one; a run of
  hundreds of concurrent readers is still to do.

---

## [Unreleased] — Subset views show where their matches sit, and keep as far as you choose

### Added

- **Show where they sit.** In a subset view, each match is drawn inside the containers its base
  draws it in: in a layer built by hand, *oracle_orders* sits under *sales* under *oracle_prod*.
  - The containers show where the matches sit. They aren't matches: never counted, and holding
    only the matches. Closed, one says how many it holds (**2 inside**).
  - Containers the base draws in another layer aren't repeated. The top row names them.
  - **Show where they sit**, in **Display options**, is on unless you turn it off, and it's your
    own choice, not part of the view. Off, each match is a row of its own, naming where it sits.
  - It costs no extra graph read: the server already reads every container on a page to name it,
    and now places them from that same read.
- **Levels and kinds.** What a subset keeps with its matches can stop at a depth: **Everything
  inside them** 1, 2, 3 levels or all; **What contains them** their parent, 2, 3 up or to the top.
  Each can keep only some kinds of entity. It stays live, at any size.
  - In the API: `contentsLevels`, `containersLevels` (1–20; unset is every level, or to the top),
    `contentsKinds` and `containersKinds` in `include`. Definitions saved before keep their hashes.

### Changed

- **The view feed** gives each match `inLayer`: how many of its nearest containers share its layer.
- **A feed page whose container paths ran late** is kept for seconds, not minutes, so the next read
  draws its containers.

---

## [Unreleased] — Subset views keep their base view's layers: each match where the base places it

A search for *oracle* across a Context View whose layers are built by hand, saved as a subset view,
used to put every match in **Other matches**. A subset that follows its base now places each match
as the base's canvas does.

### Fixed

- **Each match is in the layer its base puts it in**, not the layer of its type. That holds for
  entities placed by hand, for what children inherit from their container, and for the base's
  stamps and rules on types, tags and properties, whatever the search found them by. **Other
  matches** holds what the base places in none of its layers.
- **A match stays in its own column when its container is a match too.** Before, the canvas moved
  it into its container's column.

### Changed

- **Leaving a layer out, Search in this layer, counts and export** all go by where the base places
  each match.
- **The save sheet counts what the base places in each layer.** **Other matches** is what is left.
- **A subset rescans when its base's placements change** (a hand placement, a rule, the layers'
  order), and not when a layer is renamed or recoloured.
- **Save as view keeps a search's matches as a list too.** **Keep it · As a list** keeps them as
  a list of members, up to 5,000, each where its view places it. Saved from inside a subset view,
  the list is made from its base, with both searches. What the live sheet chose comes with it.
- **Make its own layout** says that its own layers hold matches by type.

### Known limitations

- A subset follows at most 1,000 entities placed by hand, and rules up to what a search can read
  quickly. Past that it places its matches by type, as before. The chip and the status
  (`placedByTypeReason`) say why, and the save sheet offers to keep their places as a list.
- A followed layer reads every match of the search and places each one as the base does, where it
  used to read only its own types. A broad search over a big base costs more per layer. The feed
  lane, fair share and the shared cache bound it, as they bound every feed.
- With **One placement rule for every view surface** off, the base's canvas places a few cases
  differently from its subset: a child with its own type rule, a stamped child, the child of an
  entity in the fallback layer. Entities placed by hand, and what their children inherit, agree.

---

## [Unreleased] — Subset views keep what their matches reach, in fewer layers; one Save as view

A subset view can now keep more than its matches: everything inside them, what contains them,
and one lineage step either way. It can also leave some of its base's layers out. Both are part of
its search, so it stays current at any size, and its layers, counts, search and export all follow
them. **Save as view** is now one sheet. A narrowing is kept live when what it reaches can be, and
as a list of its members when it can't. Behind the same preview switch, **Subset views**
(`searchViewsEnabled`). See *Subset views: a search's matches as a view* in Managing Views.

### Added

- **Keep with them.** Beside its matches, a subset view can keep:
  - everything inside them, however deep;
  - what contains them, up to the top;
  - what feeds them, and what they feed, one step.

  A lineage step is taken from a match or anything inside it, as a trace walks a table through its
  columns. Chosen in **Save as view…**, and changed from the **Subset of** chip with **Undo**. In
  the API, this is `include` on `POST /views/from-search` and `PUT /views/{id}/search`.
- **Fewer layers.** In a subset that follows its base, untick a layer in the sheet's preview to
  leave it out, with its matches.
  - It keeps following the base, so a layer the base adds later still arrives.
  - Editors leave a layer out, or bring it back, from the chip.
  - **Make its own layout** copies every base layer, the left-out ones too: an own layout leaves
    nothing out. The message says so, and **Undo** leaves them out again.
  - In the API, this is `hiddenLayers`. The view feed answers `404` for a layer the view leaves
    out.
- **Where each match sits.** A row in a subset view names its containers (*in warehouse ›
  sales*) without loading them.

### Changed

- **One Save as view**, from search results or from a narrowing.
  - **A narrowing is kept live** as a subset view of any size when what it reaches can be kept
    that way, with that reach already chosen. Otherwise it is kept as a list of its members, up to
    5,000.
  - **Keep it** switches between the two, and when live isn't possible the sheet says why.
  - **From search results**, **Narrow first** leads to more reach: two or more lineage steps, or
    chosen entities.
- **A layer per type found** asks the server for the kinds of entity the view holds, where it
  looks, including what it keeps with the matches. Before, it counted the first page of results.
  It is offered when saving a narrowing too.

### Known limitations

- **A layer per type found** ranks kinds by sampling the search's capped candidates (10,000 by
  default) on a very large result. The rarer kinds land in **Other matches**.
- What a subset keeps with its matches reaches one lineage step. Two or more steps, or what is
  inside the sources and consumers, are kept as a list of members, up to 5,000.
- Only a subset that follows its base leaves layers out. In an own layout (a layer per type, or
  a copy of the base's layers), a type no layer holds lands in **Other matches**. To leave a kind
  of entity out there, refine the search.

---

## [Unreleased] — One Duplicate… in the canvas menu

### Changed

- **One Duplicate in an entity's right-click menu.** The Context View offered **Duplicate** and
  **Duplicate…** side by side, told apart only by the "…". There is now one, **Duplicate…**.
  - It opens ready to make the quick copy, with the copy's name selected, so `Enter` makes it.
  - Its choices are a click away: the entity alone, the links inside the copy, and incoming and
    outgoing relationships, each counted first.
  - `⌘D` / `Ctrl+D` still makes the quick copy without asking, and the dialog says so.
- **The Duplicate dialog keeps `Tab` inside it, and gives focus back when it closes.** Its counts
  show placeholders while it reads the entity.

---

## [Unreleased] — Subset views on the canvas: keep a search's matches as a view

The canvas side of subset views. **Save as view…** on Advanced Search results keeps the
matches inside a view as a view of their own. Its layers list the matches page by page and count
them as the server does. Its header says what it shows and where its layers come from, and the
view it was made from says how many subsets depend on it. Behind the same preview switch,
**Subset views** (`searchViewsEnabled`), off by default. See *Subset views: a search's matches as
a view* in Managing Views.

### Added

- **Save as view…** on the results bar, beside **Narrow…**. A side sheet sets:
  - the name, drawn from the search;
  - where the matches are looked for: this view, or the whole data source;
  - the layout: like the view (following its layers), a layer per type found, or one layer;
  - who can see it.

  It counts what each layer would hold before saving, and a retried save answers with the view
  the first attempt made. A search that can't be kept says why on the button.
- **Layers that list a search's matches.** Each layer asks the view feed for its matches, follows
  a scan still running to its end, and pages on by the server's cursor:
  - its header reads what it lists of how many, **so far** while the count rises, and **as of**
    while a recent answer is shown;
  - an empty layer reads **No matches**;
  - past 2,000 rows a layer says how many it shows, and offers **Search in this layer**.
- **The Subset of chip** in a subset view's header: its search in words, its base, and where its
  layers come from. Editors can:
  - **Edit search…**: the search opens in the base view with the subset's search in it, and
    **Update *name*…** shows what the change adds to and takes from each layer before it saves,
    with **Undo**;
  - **Refresh** each layer;
  - **Make its own layout**, or **Follow *base* again**.
- **Subsets · N** in a base view's header, listing the subset views made from it.
- **Warnings before what reaches them.** Deleting a view, or several, says how many subset views
  then show nothing until it's restored. The view editor says how many a save changes.

### Changed

- **No hand placement in a subset view.** The server places its matches — where its base places
  them while it follows it (see the entry above), by type in a layout of its own — so the canvas
  offers no assigning, grouping, reordering, adding children, or adding entities to a layer. While
  it follows its base, its layers can't be added, renamed, removed or reordered: they are the
  base's.
- **The view editor edits a subset view's details only.** Its search and layers change from its
  header chip.
- **A subset view never lists every entity of its types.** With the preview off, or on a data
  source whose search can't list them, or with its base deleted, its layers list nothing and the
  canvas says why.

### Known limitations

- Publishing a draft that changes a base view's layers doesn't warn about its subsets. The view
  editor and deleting do.
- A capped layer offers **Search in this layer**, not yet an export of its matches. The search's
  own **Export matches** works inside a subset view.
- A search that follows lineage more than one step can't be kept as a subset view.

---

## [Unreleased] — Subset views: a search's matches inside a view, as a view of their own (API)

A search's matches inside a view can now be kept as a view of their own, a **subset view**. It
stores the search and the view it came from (its *base*), never the matches. So it is made at once
however many there are, holds any number of them, and is current whenever it is opened. This
release is the server side and the API. The canvas, and **Save as view** on search results, come
next. A preview, off by default (**Subset views**, `searchViewsEnabled`). See *Make a view of a
search's matches inside another view* in the API Guide.

### Added

- `POST /api/v1/views/from-search` (with `Idempotency-Key`) makes one.
  - **Layers:** by default it takes its base's layers, read live and placed by type, plus
    **Other matches**. When the base's layers change, the subset's do too. It can also have type
    layers of its own.
  - **Sharing:** shared like any view. Its readers need no access to the base, whose name they see
    only if they can open it.
- `POST /api/v1/{ws_id}/graph/search/view-feed` reads one layer's matches, page by page, with an
  exact count. The view's own search decides what matches; nothing a client sends can widen it.
- `GET` and `PUT /api/v1/views/{id}/search` read and change the search, or where its layers come
  from, against the hash it was read at. Each change is recorded as a version.
- `GET /api/v1/views/{id}/subsets` lists the subset views made from a view. Its count says what
  changing or deleting the view reaches.
- **Switch: Subset views: a search's matches as a view** (`searchViewsEnabled`, Experimental). Off
  by default.

### Changed

- **Searches stay fast while the data changes.** A layer's last complete page still answers for a
  few minutes after the data changes (`DEEP_SEARCH_VIEW_FEED_REUSE`, default 300 s), marked
  *as of* when it was read. Each feed's window is spread so they don't all close together. Draft
  saves change the data, so without this every busy feed would be rescanned on every save; now
  each one is scanned at most once a window.
- **Feed scans have their own lane.** Only the request moving a scan on takes one of this server's
  feed slots (`DEEP_SEARCH_VIEW_FEED_LANE`, default 2) and a token of the workspace's `view-feed`
  fair share, and only while it holds the scan. An answer from what is already there, or a wait on
  a scan another request is moving, takes neither: hundreds reading a scan in flight hold no slots.
  With every slot busy, a first page serves a recent answer (with none to give, a 429 with
  `Retry-After`), and a scan in flight answers as it stands.
- **Feeds are shared.** A page is cached under where its matches are looked for and the layer's
  types, not under the view. Every view and viewer asking the same question share it.
- **A search inside a subset view stays inside it.** Advanced Search, rule counts, exports and
  Narrow in a subset view all meet its search, in its base's scope. Readers who can't open the
  base don't see what the base holds: its roots aren't listed, and a shared link can't list its
  properties, look names up across it, or show the statement a search runs.
- **A view's search is the server's to write.** `POST /api/v1/views` drops a `search` or a
  `membership` sent with it. A settings save keeps the stored search, and a layout save holds a
  subset's layers to type layers. A file can't bring in a search this server wouldn't keep, or
  replace a subset view with an ordinary one, or the other way round.
- **A data export of a subset view is refused.** It places nothing, so it would have been the
  whole data source. Its matches are exported from its search.

### Upgrading

- One migration, `20261103_1200_subset_views`, adds `views.subset_of` with a partial index. It is
  additive.
- New settings: `DEEP_SEARCH_VIEW_FEED_REUSE`, `DEEP_SEARCH_VIEW_FEED_LANE`,
  `DEEP_SEARCH_VIEW_FEED_MAX_ROWS`, `GRAPH_CACHE_ENABLED_VIEW_FEED`, `FAIR_SHARE_VIEW_FEED_RATE`
  and `FAIR_SHARE_VIEW_FEED_BURST`. Turn the switch on once the web app that ships with it is
  deployed.

### Known limitations

- **Placed by type** — no longer: a following subset now puts each match in the layer its base
  places it in, hand placements and rules included (see *Subset views keep their base view's
  layers* above). Past what a subset follows (1,000 entities placed by hand, or rules too costly to
  read), it still places by type, and says why.
- **Published data only.** Subset views read the published graph: entities created in a draft
  appear once it is published.
- **Up to 2,000 rows a layer** are listed (`DEEP_SEARCH_VIEW_FEED_MAX_ROWS`). Past them, a layer
  says so; search in it, or export, for the rest.
- **When the cache Redis is down,** feeds answer busy until it is back.
- **A deleted base** leaves its subsets without layers until it is restored.
- **Moving between environments.** A subset imported into another environment names its base by
  its id there too: until it can be matched there, it waits as if its base were deleted.

---

## [Unreleased] — Context View: keep a narrowing as a view that keeps itself up to date

A narrowing showed one corner of a large view, for one person, until they put it away. Now it can
be **saved as a view** of its own on the same data, with its own layers, sharing and versions.
It keeps itself up to date: opened after its data changed, it brings itself up to date first,
so what newly matches arrives and what stops matching leaves. Or it stays a snapshot. Part of the
Narrow preview, off by default. See *Keep a narrowing as a view* in the User Guide.

### Added

- **Save as view** on the Narrowed bar and in the Narrow window. The panel previews the layers the
  view would start with and what lands in each. The layout can be:
  - like the view you are in;
  - from a layout template;
  - by type;
  - by lineage stage.

  It counts the entries against the 5,000 a view can hold. Over the limit, it says what would
  help, and nothing is saved.
- **Auto-updating** and **Snapshot** chips in a view's header. The chip shows what the view is
  made from and the view its search runs in. It also shows the last update and what that
  changed. Editors can:
  - **Refresh now**;
  - **Freeze as it is**, or **Resume updates**;
  - confirm or keep out an update that would remove a lot;
  - bring back entities kept out, and stop always including entities.
- **Keep out of this view**, **Always include** and **Stop always including** on a right-click
  of a member, each with **Undo**.
- API:
  - `POST /api/v1/views/from-members` (with `Idempotency-Key`);
  - `GET` and `PUT /api/v1/views/{id}/membership`;
  - `POST …/membership/members` and `POST …/membership/refresh`;
  - `POST /api/v1/{ws_id}/graph/members/plan` to preview.

  All are open to API keys, and the recipe is in the API Guide.

### Changed

- **A layout save keeps a view's members.** A canvas save, a draft and its publishing, a restored
  version and an import can no longer add or drop the members of a view made from a query. Where
  people put members is kept, and remembered for the next update.
- **An update is data, not an edit.** It stamps the view's data freshness, not its "last edited",
  and writes no version.
- **A view package carries the members.** An auto-updating view's versions leave its members out,
  so its package takes the members it holds when it is packaged. A snapshot's package takes the
  members its version holds.
- **Large removals wait.** An update that would remove at least half of a view (and at least 50
  entities) waits for an editor to confirm it.
- **Short answers are never applied.** When the graph answers short, the view keeps its last
  members.
- **Brought up to date when opened.** No background worker: opening an auto-updating view asks
  `POST /api/v1/views/{id}/membership/refresh?trigger=open`, which anyone who can read the view
  may. Nothing is read from the graph unless the data or the view's query changed since it was
  last worked out; one opener works it out while others wait on it; at most once every 30 seconds
  per view; and a large removal still waits for an editor.

### Upgrading

- One migration, `20261103_1000_live_views`: a `view_membership_state` table. It is additive.

### Known limitations

- A view made from a query lists at most 5,000 entries. Large, scattered result sets are what
  subset views are for.
- An auto-updating view nobody opens isn't updated: it catches up the next time it is opened.

---

## [Unreleased] — Context View: Narrow the canvas to some entities and what they reach

A large view is read a corner at a time: one table and everything inside it, a dashboard and everything
that feeds it. Until now the canvas could only show the whole view, or a search's matches with their
containers. **Narrow** keeps the canvas to the entities you choose and as much of their surroundings as you
ask for. A preview, off by default. See *Tracing Lineage on the Canvas* in the User Guide.

### Added

- **Narrow** on a Context View, from an entity's right-click menu (**Narrow to this…**), the selection bar
  and the search panel's results. Reaches:
  - one or two levels inside;
  - sources and consumers one step out, with what is inside those;
  - the entire upstream or the entire downstream;
  - or each part set by hand, up to 25 steps or all the way.
- The **Narrow** window shows how many entities each part adds as it changes, a preview spread over the
  view's layers in their colours, and every limit the answer reached, in words.
- A narrowed canvas says so in a bar at the top, with **Edit**, **Link** and **Show everything**.
  - A collapsed entity shows how many of the narrowing are inside it.
  - A source or consumer shows how many steps it is from the starting points.
- **A narrowing travels as a link** (`?narrow=`). One that starts from a search carries the search, so it
  opens on the matches as they are then.
- `POST /api/v1/{ws_id}/graph/members` answers the same question for any caller, an API key included:
  - given starting points (URNs, or a search) and how far they reach, it returns each entity in scope with
    why it is in scope and how many steps away;
  - it also returns the containers each entity sits in, counts for each part, and every limit reached.
  - It is the one resolver behind Narrow, and later behind views made from queries and targeted exports.
  - Recipe in the API Guide.
- **Switch: Narrow: chosen entities and what they reach** (`viewMembershipEnabled`, Experimental). It is
  off by default. Sources and consumers also need **Lineage trace**.

### Changed

- A narrowing is worked out once on the server and shared by everyone asking the same question. It is
  cached under the question's hash and the data's generation, so a data change makes the next answer
  fresh. It goes through the same load shedding as a trace: one fair-share token, and each graph
  statement takes its own slot.
- A short answer (out of time, or a part of the graph that didn't answer) is kept for seconds and never
  as last known good. A capped answer is the answer, and keeps the full time.

### Fixed

- **Right-click menus always fit the window.** On every canvas, an entity's menu opened low on the screen
  ran off its bottom edge, and the actions below could not be reached. The menu now opens above the
  pointer (or to its left) where it would run off. When the window is too short for it, its actions scroll
  under its header, with a fade while more are below. The wheel scrolls the menu, not the canvas behind it.

### Upgrading

- No migration. `GRAPH_CACHE_ENABLED_MEMBERS` (default `true`) turns the shared answer off.

---

## [Unreleased] — Context View editing: connect by clicking, layers anywhere, Duplicate…

Three everyday edits on a wide Context View were harder than they had to be: a link had to be dragged
across the canvas with the mouse held down, a new layer could only be added at the far end, and
Duplicate dropped every relationship to the rest of the graph. See *Editing in a Draft* in the User
Guide.

### Added

- **Connect by clicking.** A click on a row's **+** arms a link; the next click on an entity makes it.
  Nothing is held, so the target can be scrolled to, jumped to with the Layer Strip, or searched for.
  The source glows, a line follows the pointer, and the entity under it is ringed green when a
  relationship fits or red with the reason when none does. A strip at the top of the canvas says
  what it is waiting for; a stray click shakes it rather than cancelling. When only one relationship
  fits, the link is made at once with **Undo**; `⌘`/`Ctrl`-click picks several targets for the bulk
  card. Dragging still works.
- **A Connect tool** in the edit toolbar (`C` with nothing selected): click where a link starts, then
  where it goes, and repeat. **Done** or `Esc` turns it off.
- **A layer menu** on every column header and every Layer Strip pill: insert a layer to the left or
  right, rename, recolour in one click, move left or right, fold, delete with **Undo**. A **+** on each
  header's left edge inserts a layer in the gutter there. A new layer lands in place, in a colour its
  neighbours don't wear, with its name open for typing.
- **Duplicate…** (`⌘⇧D` / `Ctrl-Shift-D`, and in the right-click menu): copy an entity alone or with
  everything inside it, with the links inside the copy, its incoming relationships and its outgoing
  ones — read from the server, each counted before anything is staged — under a name you choose.
  More than 2,000 entities, or 500 relationships either way, is refused in words.

### Changed

- **⌘D** (Duplicate) says what it made and offers **Undo**, which takes the whole copy back at once.
- A selection holding a parent and its child duplicates the parent once, not the child twice.

### Fixed

- A duplicate's description is its own description again, not a user property named `description`,
  and its source system is copied. Its qualified name, an identifier, is not.

---

## [Unreleased] — Versioning: graph residency

FalkorDB holds a copy of every versioned graph, and until now nothing chose which: a graph stayed
loaded however long it went unread, and the per-provider count budget's evictions were undone by
the projection poll within seconds. Residency decides, per graph by a class a system administrator
sets and per cluster master by its memory, which copies FalkorDB keeps, places every new platform
key on the master with the most room, and lets an administrator adopt a customer's key onto a
platform key. Postgres stays the only source of truth: an evicted graph is read from it, and loaded
again when it is needed. Off by default: a system administrator turns it on under Admin → Features
→ Graph residency, with no redeploy. See `docs/versioning/17-forks-and-residency.md` §10–§19.

### Added

- **Graph residency is a switch: Admin → Features → Graph residency** (`residencyEnabled`, a preview
  in Lineage, needing Version control). It ships off, on a new deployment and after the upgrade, and
  an administrator turns it on and off with no redeploy or restart. Turning it on asks first, saying
  what it means, with **Read more**. Reads never depend on it (Changed, below); the versioning
  worker reads it from the feature store at the start of every capacity pass, and decides there:
  - on: nothing is evicted for 90 seconds after the capacity leader first saw it on — the grace
    period, kept on the platform settings row, so the same for every worker and across restarts —
    and every graph's idle clock starts again then;
  - off: a pass evicts nothing, and brings every graph out of FalkorDB back through the load queue
    and admission, one load per master at a time as room allows, until none is left;
  - unreadable: the pass does nothing.
- **What turning a switch on means** (`feature_definitions.impact_when_on`), for any switch:
  seeded from the code and editable like `impact_when_off`, served as `impactWhenOn`, and the "When
  it's on" lead of the switch's pane. A switch that declares it opens **Turn on <name>?** before it
  is saved: **Turn on for everyone**, or **Keep it off**. A switch with a page in the docs
  (`help_url`) shows **Read more**.
- **Residency in the activity log.** Who turned it on or off, and when, is the switch's history
  (`feature_flag_changes`) and `platform.feature_flag.changed`. What residency then does is the
  system's (no actor), each phase change once, filed under the switch:
  `platform.residency.grace_started` `{onSince, evictionsFrom, graceSecs}`,
  `platform.residency.evictions_allowed`, `platform.residency.turned_off` `{toBringBack}` and
  `platform.residency.reload_finished`; and each graph evicted or loaded:
  `platform.versioning.graph_evicted` `{graphId, workspaceId, dataSourceId, master, bytes, reason}`
  and `platform.versioning.graph_loaded` `{…, master, bytes, secs}`.
- **Residency classes.** **Always** (never evicted), **Standard** (evicted when unread for 7 days, or
  earlier under memory pressure, and loaded again on its next read) and **Coldline** (evicted after
  an hour unread, and loaded only when a request needs FalkorDB, or on a canvas read of a graph
  larger than 500,000 entities). Only keys the platform minted are evicted; a customer's own graph
  behaves as Always until it is adopted, and forks are outside residency: a fork has no key, and a
  fork that reads through its root's store counts for its root. A new graph gets the policy's
  default class, Standard unless changed. A graph's idle time counts from the moment residency is
  turned on, each time it is.
- **The capacity loop**, on the projection lane, every minute, one worker leading. Per master it
  evicts Standard and Coldline graphs past their idle time, and from 80 % of the master's memory the
  idle-longest Coldline graphs and then Standard graphs by oldest read, down to 70 % — making up any
  eviction the evictor refuses from the next candidates. Never an Always graph, a customer's key, a
  key another data source or catalog entry reads, a graph whose data source has a rollup job pending
  or running, a graph being read or one with a projection pass in flight, nor anything on a master
  that cannot be read or is loading its dataset. A graph whose size is unknown is never evicted for
  pressure. Each eviction records why (`idle_standard`, `idle_coldline`, `pressure`; `lost` when
  liveness finds its master lost the key; `load_stalled` when a load's ontology stays unreadable),
  and the graph stays evicted until it is loaded.
- **Loading a graph again goes through admission.** A load seeds a fresh platform key on the master
  of its provider with the most room, and starts when the graph's measured size (or its nodes and
  edges in history times 550 bytes) times 1.3 fits under that master's 80 % mark, after what the
  aggregation write governor and the loads and full projections in flight there hold; one per master
  at a time, none while the master forks for persistence, loads its dataset or cannot be read, in
  the order the loads were asked for. One that does not fit waits (`waiting_capacity`, logged and
  counted, a first seed's too) and is tried again each pass. One that room alone would let in on a
  master forking or taking a load now waits for that master. For the first of a provider's that fits
  on neither, room is made on the master it would go to — graphs unread for longer than the Coldline
  idle time, in practice Standard ones by oldest read, never an Always or leased one, only as many
  as it lacks, and none in a pass that could not read sizes — and that master is kept for it for the
  pass; when no room can be made it holds nothing. Later loads that fit go ahead. A new graph's
  first seed is admitted the same way, and a package seed's copy before its first write: it waits
  while its master is busy, stops only when the copy would not fit, and its room is reserved until
  the copy is written. A loaded key serves reads only once its summaries are rebuilt too (not while
  its ontology cannot be read): each load asks for the build under its own key, and asks again every
  10 passes without it; a load whose ontology stays unreadable for more than 10 passes goes back to
  evicted, its key dropped, and the next read asks again.
- **What asks for a load:** a person's read of a Standard or Always graph; a request only FalkorDB
  can answer — deep search, node degrees, a native query, which answer **503** `graph_loading` with
  `Retry-After` meanwhile; `POST /api/v1/admin/versioning/graphs/{gid}/load` (Load now, recorded as
  `platform.versioning.load_requested`); setting a graph to Always; an operator's rebuild or move.
  On a fork that reads through its root's store, the root's load: a person's read of the fork reads
  the root's Postgres meanwhile, and deep search on it answers as on the root until the root is in.
  A native query on a fork is **501** at once, and asks for nothing. A fork past
  `GRAPHVER_FORK_REWIND_MAX` reads nothing of its root's, and asks for nothing.
- **Placement by free memory.** Every new platform key — a reload after eviction, an adopt, a move
  without an explicit key — goes to the master of its provider with the most room after what is held
  there, among those free to take a load: the graph's platform key whose hash tag lands on that
  master's slots, else on the next master's. Every master of the provider's topology is read, not
  only those holding a versioned graph's key; one with no `maxmemory` ranks after those whose room
  is known, and takes a key or a load only when none of those is free. A master the capacity pass is
  making room on for a waiting load takes no other key or load that pass. A move's or an Adopt's
  placement, admission and commit are one step against the capacity pass and each other.
- **Adopt** (`POST /api/v1/admin/versioning/graphs/{gid}/adopt`, system administrators): a graph
  that projects into the customer's own FalkorDB key moves onto a fresh platform key on the same
  provider, reseeded from Postgres a page at a time, Postgres serving its reads until it catches up;
  from then its residency class applies. The customer's key is left exactly as it was — never
  written, dropped, renamed or retired — so changes other tools keep making there no longer show,
  and Bring into history no longer sees them; it keeps its memory, and the platform key holds the
  ontology's spelling of each type. Refused as a move is (a running rollup job checked again just
  before the commit), and **409** `lock_busy` while a projection pass writes the graph's key;
  recorded as `platform.versioning.projection_adopted`.
- **The residency policy**, every value changed live, with no redeploy, by a system administrator:
  `GET` and `PUT /api/v1/admin/versioning/residency-policy` (each value as saved, its default and the
  value in force, and who changed the policy last and when; `-1` clears one; **422**
  `invalid_residency_policy` `{field}` for a value out of its range or contradicting another;
  recorded as `platform.residency_policy.updated`), and `POST …/residency-policy/preview`: what the
  next pass would evict, load and hold on each master with the proposed values, acting on nothing.
- **A graph's class** is set by `PUT /api/v1/admin/versioning/graphs/{gid}/residency {"class"}`
  (system administrators). Always on a graph out of FalkorDB has its room checked first: **409**
  `capacity_insufficient` `{master, shortfallBytes, reason}` when its load would not fit; a master
  busy or forking now does not refuse it, as setting the class writes nothing. Recorded as
  `platform.versioning.residency_changed`. The graph routes answer **409** `not_for_forks` for a
  fork.
- **Admin screens.** Admin → Infrastructure → Versioned graphs shows each graph's class and whether
  it is in memory, with a class selector, **Load now** and **Adopt…** (behind a confirmation that
  says what changes); **Residency & eviction** shows every policy value with its default and unit,
  each master's memory against the start and stop marks, who changed the values last, and where
  the switch is — "Graph residency is on. Evictions start at 10:42 (grace period).", "Graph
  residency is off. 12 graphs are being brought back as memory allows." — and saves behind a
  confirmation that says what the next pass would do. `GET …/residency-policy` carries the same as
  `switch` `{enabled, onSince, evictionsFrom, phase, reloading}`. A data source's Versioning tab
  shows the class and the state, read-only.
- **The watermark and the fleet inventory say the class and the state** (`residency`,
  `residencyState`: `resident`, `evicted`, `rehydrating` or `waiting_capacity`, null with no key,
  with `evictedReason`, `lastReadAt`, `sizeBytes`, and `rehydratingSince` while a graph is being
  loaded), the inventory filters by the two new states, and the projection-lag probe counts them.
- **Metrics**: each master's used and maximum memory, graphs per class and state, evictions by
  reason, loads started and completed, loads that began to wait, and the age of the oldest load in
  flight (`versioning_residency_*`). The standalone versioning worker serves its metrics on
  `METRICS_PORT` when `METRICS_ENABLED`; a port it cannot bind never stops it.

### Changed

- **Reads honour residency's states whatever the switch says.** A graph `evicted`, `waiting_capacity`
  or `rehydrating` is read from Postgres, its FalkorDB-only work answers **503** `graph_loading`, a
  person's read asks for its load, and the stats probe skips it, with the switch on or off: only
  residency writes those states, and off they are being brought back. A person's read costs no
  statement of residency's own, on or off: whether its graph is in FalkorDB is read from the
  watermark it loads anyway (a fork's read with the switch on reads its root's state once more,
  after holding the root).
- **No projection pass reseeds an evicted graph on its own**, whatever the switch says: it comes back
  through a load, admitted.
- **A switch's change reads as words in the activity log**, for every switch: filed under its name,
  "Turned Lineage trace off".
- **With residency on, a person's read holds its graph first**: it takes the graph's read lease (120
  seconds, refreshed at most every 30 seconds per process, in one round trip, waited on for at most
  100 ms) before it reads the watermark, and the evictor checks the lease again after its
  compare-and-swap, so a graph is not dropped under a read. When a person reads a graph is recorded
  (`last_read_at`, written by each process once a minute). Canvas reads, live exports, native queries
  and the v2 router all count; background reads do not.
- **Nothing writes to FalkorDB without admission**: a move of a graph out of FalkorDB only changes
  its pin and asks for its load again, and the watermark reset sends a load in flight back to the
  queue, on or off. With residency on (or its switch unreadable), liveness marks a lost platform key
  evicted (`lost`) instead of reseeding it at once, and a move of a graph in FalkorDB is
  admission-checked on its new master (**409** `capacity_insufficient`), deciding which it is from
  the graph's state read under the capacity lock.
- **The count budget is no longer run**, on or off: off, what it evicted would only be loaded back.
  Its evictor never takes an Always graph.
- **The projection-lag probe's worst list leaves evicted graphs out**: they lag by design. The stats
  probe no longer reads a graph out of FalkorDB (it recorded 0 nodes and 0 edges). Check sync skips a
  graph out of FalkorDB, or being loaded, and says why.
- **Data health** reads a graph being loaded, or waiting for room, as such — not as "versions
  behind" — and keeps polling until it is back.

### Upgrading

- **Run the migrations.** `20261030_1300_gv_ps_residency` (graphver: `projection_state`'s `residency`,
  Standard for every graph, `last_read_at`, `evicted_reason`, `size_bytes`, `size_measured_at`,
  `rehydrating_since`, and the `rehydrating` and `waiting_capacity` statuses) follows
  `20261030_1200_ds_fork_of`; with a separate `GRAPHVER_DB_URL` the versioning worker adds it on
  start. `20261030_1400_residency_policy` (management, on `platform_settings`: the policy's values
  and who changed them last, and the capacity leader's `gv_residency_on_since` and
  `gv_residency_phase`, all unset) follows it, and `20261102_1000_feature_impact_on` (management:
  `feature_definitions.impact_when_on`) follows that. Each waits at most five seconds for its locks
  and can be run again. Downgrading the first turns a graph waiting for room or being loaded into an
  evicted one, which the code before reseeds.
- **Residency is off until a system administrator turns it on:** Admin → Features → Graph
  residency, once every pod runs this release. There is no deploy setting:
  `GRAPHVER_RESIDENCY_ENABLED` is gone, and is ignored if set. The policy and the classes can be set
  while it is off; they apply once it is on.
- **Give every FalkorDB master a `maxmemory`** before turning it on. Without one there is no memory pressure to measure:
  idle eviction still runs, loads are admitted without a limit, and placement ranks the master after
  every master whose room is known.
- **Turning it off brings evicted graphs back as memory allows**, through admission, and until then
  they read from Postgres: make room first if many are out (Always on what must stay, or more
  memory).
- **The per-provider count budget is no longer acted on**, on or off: `GRAPHVER_FALKOR_MAX_RESIDENT`,
  `GRAPHVER_FALKOR_BUDGETS`, `GRAPHVER_EVICT_SECS` and a provider's `falkor_max_resident` evict
  nothing. Graph residency replaces them; a later release removes them.
- **Scrape the versioning worker** on `METRICS_PORT` if you collect metrics.

### Known limitations

- **A graph's first key is placed only with residency on**, where its first seed is a load; off, a
  blank model's key is its data source's name. A converted source's is the customer's own until it
  is adopted.
- **A lease the broker does not take within 100 ms** leaves that read unprotected: an eviction at
  that moment can still drop the key it is reading.
- **A load has no timeout.** While its summaries cannot be built, the graph keeps reading from
  Postgres; `rehydratingSince` and `versioning_residency_oldest_rehydrating_seconds` show how long.
- **`GRAPH.MEMORY USAGE` answers in whole MiB**: a key under 1 MiB is recorded as measured with no
  size, and keeps its estimate. The estimate leaves rollups out (they are not in history).
- **Load requests live on the broker.** One the broker loses is asked again by the next read, or the
  next pass for a waiting or Always graph. While the broker is down every read lease counts as held:
  nothing is evicted. A pass waits at most about 100 ms for each lease it reads, and asks no more
  after the first that goes unanswered.
- **The disaster-recovery watermark reset is not admitted**: it rewrites, in place, keys the restored
  server already holds.
- **Turned off, reads are not leased**, and the leader sees the switch off only at its next pass: an
  eviction in between can drop a key a read is using. Turned off and on again before that pass, the
  switch is never seen off: no new grace period starts.
- **A graph that never fits stays waiting** after the switch is turned off, reading from Postgres,
  until memory is freed.

## [Unreleased] — Versioning: forks you can work in

A fork used to be a graph and nothing else: its data source id was minted for the graph and stored
nowhere, so views, the canvas and the data-source routes could not name it. Forking now makes a data
source as well, governed by its parent's settings, which goes to the trash, back and away with the
fork and moves with its parent. It reads its root's published graph with its own changes laid over
it, as a draft reads main's, and never has a FalkorDB graph of its own: the copies earlier releases
made of forks can be dropped. Each of a fork's commits records which parent commit it reads, and a
fork takes its parent's newer commits with Update from parent, settling what both changed there; its
review then merges only up to date with its parent, as a copy of its own changes. The screens fork a
data source, list its forks, and update and propose a fork, from its parent's Versioning tab and from
the fork's own pages. See `docs/versioning/17-forks-and-residency.md`.

### Added

- **Forks are opt-in: Admin → Features → Forks** (`forksEnabled`, a preview in Lineage, needing
  Version control). It ships off. While it is off no fork is made and a fork is read-only: a
  change to its graph or its drafts, Update from parent, and opening, approving, editing or merging
  its reviews, answer **403** `feature_disabled` ("Forks are turned off for this deployment. …"),
  and the job a large publish, update or merge on a fork runs as refuses the same way. Listing and
  reading forks and their jobs, moving them to the trash and back, closing their reviews, and the
  purge, the reaper and the backfill keep working; no parent graph is touched, and nothing is
  deleted.
- **A fork is a data source of its own.** `POST /api/v1/{ws}/versioning/graphs/{gid}/forks` takes an
  optional `{name}` (1–80 characters) and answers its `dataSourceId` too: a data source in the
  parent's workspace, on its provider, labelled `"<parent label> · <name>"` (without a name, `Fork`
  and the end of its id). Its graph name is always `null`. A fork that cannot be made takes its data
  source with it. `GET …/forks` gives each fork's `dataSourceId` and `label`, and forking is recorded
  in the workspace's activity (`workspace.versioning.fork_created`).
- **Every data-source answer says what it was forked from**: `forkOf` `{dataSourceId, graphId}`, or
  `null`. `GET /api/v1/admin/workspaces/{ws}/data-sources?includeForks=true` lists forks' data
  sources too.
- **Each commit of a fork records the parent commit it reads** (`graphver.fork_bases`; today the fork
  point). Every as-of read of a fork follows it — its state, heads, bounded values, what changed in a
  window, time travel, restore and export — so a fork can later take its parent's newer commits by
  adding a row, and every earlier commit of the fork still reads what it read.
- **Update from parent.** `POST …/graphs/{fork}/update-from-parent` takes the parent's changes into a
  fork as one `sync_parent` commit, with the parent commit the fork reads from it on (a new
  `fork_bases` row; time travel before it reads the old base). What only the parent changed shows
  through and writes nothing; what both changed is 3-way merged against the parent as the fork last
  agreed with it. Fields both changed differently answer **409** `fork_update_conflicts`
  `{conflicts, seeds}`, settled field by field by `resolutions`, as a pull's are, and only those
  (**422** `resolutions_without_conflict` names any other). What the two sides' changes would break
  of the fork's hierarchy together — a node in two parents, a duplicate, a loop, a node left outside
  the parent its type needs — is a conflict too (`kind: "structure"`). What it writes faces the gate
  every write does, by the fork's ontology, and it takes `workspace:datasource:publish`. A node the
  parent deleted takes the fork's own edges on it with it, and an edge the parent drew to a node the
  fork deleted is deleted on the fork. It holds only the fork's lock, so it never waits on the
  parent's publishes. → `{commitId, parentSeq, wrote, upToDate}`; recorded as
  `workspace.versioning.fork_updated`. One that would merge, or delete in its cascades, more than
  `GRAPHVER_SYNC_PUBLISH_MAX_CHANGES` entities runs as a `fork_update` job pinned to the parent's
  head (**202**; poll `GET …/graphs/{fork}/update-jobs/{jobId}`), one per fork at a time; one refused
  for conflicts keeps the first 100, their entities' seeds and the `total`. A
  `sync_parent` commit that wrote no rows keeps the fork's review approved; one that wrote rows makes
  its approvals stale. Drafts on the fork read as behind, and take it with Pull latest. A
  `sync_parent` commit is not reverted, nor the fork restored to before its latest update (**409**
  `crosses_update`): fork again from that point instead. Right after a fork's review merged, the
  fork still reads its parent from before the merge; an update then writes a commit with no rows
  that moves that base, so its reads stop counting its merged changes twice toward the ceiling.
- **A large fork review merges as a job.** One whose fork changed more than
  `GRAPHVER_SYNC_PUBLISH_MAX_CHANGES` entities since its last merged review merges as a `fork_merge`
  job from either merge route (**202**, polled at the parent's `…/publish-jobs/{jobId}`). It pins the
  fork's head and holds the review `merging` until the job ends (another merge of it, closing it or
  changing its reviewers is **409** `job_active`; the reviews inbox and lists show it as Merging, in
  progress); a refused job hands it back at once, and the worker's reaper one whose job died. Its
  approvals are judged when it runs: a content commit on the fork after it was queued makes them
  stale, and the job is refused for the reviewers to look again.
- **A fork says how far it is from its parent.** Each live fork in `GET …/forks` carries `ahead` (the
  entities it changed since its last merged review, or its fork point), `behind` (those its parent
  changed that it has not taken in), `updateRecommended` (what Update from parent can fix: `behind`
  reaches `GRAPHVER_FORK_REWIND_WARN`, default 50,000, or its reads are past the ceiling and taking
  in its parent's changes would bring them back under), `readsFrom`
  (`overlay` or `postgres`) and `countsCapped` (a count stopped at `GRAPHVER_FORK_REWIND_MAX`).
- **Screens to work in a fork.** A data source's Versioning tab has **Fork** (managers: a name, and
  the server's words when it refuses), and its Forks list shows each fork by its label, who made it
  and when, "4 ahead · 2 behind" and when an update is recommended, with **Open** (the fork's own data
  source), **Update from parent** (publishers) and **Propose to parent**. Update from parent says what
  it took in, follows a large update's job until it ends, and opens the pull's conflict resolver on
  `fork_update_conflicts`, sending the resolutions back. Propose to parent asks for a title, a
  description and reviewers and opens the review, or the fork's open one; behind its parent it says
  "Update from parent first". A fork's own Versioning tab, and the canvas of a view on it, carry a
  strip: "Fork of <parent>" (a link back), how far it is, and the two actions. The workspace page opens
  a fork's data source from `?ds=` (without Delete or Move, which a fork's data source refuses), and so
  does Admin → Infrastructure → Versioned graphs (**Open source** on a fork's row). The review drawer
  shows a fork's review being merged by its job, stays on it once merged (its receipt and **Revert this
  merge** are the parent's), and offers Update from parent when the merge says the fork is behind. While
  forks are off the screens offer none of Fork, Update from parent, Propose to parent, or approving
  and merging a fork's review, and say forks are turned off; forks stay readable.

### Changed

- **A fork's settings are its parent's.** Its ontology, restriction, access level, identity and name
  properties and draft policy are copied when it is made, and every change on the parent is made on
  its forks, forks of forks too, in the same transaction. Changing one on the fork's own data source
  is **409** `fork_settings_follow_parent` `{fields}`, and nothing of the request is kept; its label
  stays its own. A view over a fork is restricted when its parent is.
- **A fork's data source goes where its graph goes.** Trashing a fork tombstones its data source,
  restoring it brings it back, and its purge deletes it. Moving a data source carries its forks'
  data sources, trashed ones too, and the views on them, in the same transaction; undo brings them
  back. A permanent delete purges the source's trashed forks first, and a live fork refuses it
  (**409** `live_forks`) — now also when the source has nothing published. The versioning reaper
  keeps each fork's data source in step with its graph, and deletes one left without a graph after
  ten minutes (a fork whose making crashed). When a fork's data source is deleted, the views on it
  go to its nearest live parent, losing the fork's draft they were pinned to.
- **A fork reads through its root's published graph.** Its `main` is read as a draft's is: the
  FalkorDB graph of the data source at the top of its fork chain, with a patch set of what either
  side changed since they parted laid over it, classified from content hashes, its values loaded as
  a read serves them, kept per fork head and extended when only the root moved. A root still catching up, evicted
  or in the trash is read from Postgres instead, the same data more slowly, and so is a fork whose
  patch set would pass `GRAPHVER_FORK_REWIND_MAX` (default 200,000) entities. Looking up an entity
  the fork never changed by its URN finds it. Deep search on a fork runs in the root's graph, without
  the fork's own changes, and its notes say so (**501** while the root catches up, or past the
  ceiling); native queries are **501** `native_query_unavailable`: run them on the parent.
- **No fork's data source reaches a FalkorDB graph of its own.** Its writes are commits; the provider
  registry hands out its parent's graph read only. Anything that needs a data source's own store — an
  aggregation trigger, a dedicated rollup graph or projection mode, a projection move, bringing
  outside changes into history — is **409** `fork_has_no_store`, and making one the workspace's
  default is **409** `fork_not_primary`. Probes, stats, silent-source alerts, the reconcile sweeper
  and the capacity views leave forks out.
- **A fork gets no FalkorDB copy.** Forking pins no key, and the projector never projects a fork: a
  fork's rebuild is **409** (no target), and Check sync answers `skippedReason` for it. A fork's
  watermark is its root's, the graph it reads through (`readsThrough`), and the fleet inventory no
  longer shows a fork as behind; the liveness check leaves forks out.
- **A fork has no stats.** Nothing polls them — they would compose the whole graph — and a stats read
  of a fork's data source answers `status: "unavailable"` (`missing_fields:
  ["not_available_for_a_fork"]`) instead of "computing" for a poll that never lands.
- **A fork's review merges only up to date with its parent.** Both merge routes answer **409**
  `not_up_to_date` `{reason: "parent_moved", behind}` while the parent has changes the fork has not
  taken in: Update from parent first. The merge is then a copy of the fork's own changes since its
  last merged review, each the fork's value against the parent's — no 3-way merge, so no
  `merge_conflict` and no `resolutions` at the merge; conflicts show at the update. It is planned from
  content hashes and copied from the fork's rows inside Postgres, a page at a time past
  `GRAPHVER_SQUASH_PAGED_ABOVE`, as a draft's narrow squash. A review's preview, diff and summary
  show what it would write, against the parent as the fork last agreed with it, and a review opens
  `mergeable` with no conflicts recorded. What a fork's merge landed is not its parent's change for
  it to take: right after a merge it is up to date (`behind` 0), and its next update does not raise
  what it merged as a conflict.

### Fixed

- **A managed data source that names no graph no longer reads its provider's default graph**: the
  provider registry refuses it, where it used to hand out whatever graph the provider defaulted to.
- **An edge a draft changed only in its properties is counted once.** The draft's overlay added it
  where the published graph already had it, so rollups, degrees and its source's child count were one
  too many. It now serves the draft's value and counts the edge where it runs.
- **A node main moved since a draft branched is listed where the draft has it.** The draft took it
  out of its new parent's count but still listed it there, as well as under its old parent; a
  top-level node main put under a parent showed under it and nowhere at the top level.
- **A flow a draft deleted comes off its rollups where main counted it**, also when the draft moved
  one of its ends: it came off under the container the draft moved the end to, and main's cell
  stayed.
- **A draft no longer shows main's later edit of an edge's properties.** The draft reads main as it
  was when the draft branched, but an edge main changed only in its properties since read as main
  has it now.

### Upgrading

- **Run the migration for Update from parent and merging.** `20261101_1000_gv_fork_sync` (graphver:
  `commits.kind` allows `sync_parent`, `merge_requests.status` `merging`, `jobs.job_type`
  `fork_update` and `fork_merge`) follows `20261102_1000_feature_impact_on`. Widen-only, both ways; it
  waits at most five seconds for each lock and can be run again; with a separate `GRAPHVER_DB_URL`
  the versioning worker applies it on start.
- **Merging a fork whose parent moved now needs an update first.** Clients that merged such a review
  get **409** `not_up_to_date` `{reason: "parent_moved"}`, where they got a 3-way merge (and
  `merge_conflict`) before: call `…/update-from-parent`, settle its conflicts, and merge.
- **Run the migrations.** `20261030_1100_gv_fork_bases` (graphver: `fork_bases`, with each existing
  fork's fork point) follows `20261030_1000_gv_mr_merged_seq`; with a separate `GRAPHVER_DB_URL` the
  versioning worker adds it on start. `20261030_1200_ds_fork_of` (management:
  `workspace_data_sources.fork_of_data_source_id`, its index, and `ck_ds_fork_no_key`, which keeps a
  fork's data source from naming a graph) follows it. Both wait at most five seconds for their locks
  and can be run again. The second will not downgrade while forks' data sources exist: the code before
  it reads a data source that names no graph from its provider's default graph, so delete them first.
- **Forks are off by default, also after the upgrade.** A system administrator turns them on under
  **Admin → Features → Forks**. Until then existing forks stay readable and can be moved to the
  trash and restored, but take no change.
- **Existing forks get their data sources on the reaper's first pass** after the upgrade, labelled
  `"<parent label> · Fork <end of its id>"`, while their parent's data source exists. A fork already
  in the trash gets none, and is purged as before.
- **The data-source routes refuse a fork's data source.** Delete, permanent delete, restore, move,
  move preview and transfer requests on one are **409** `use_fork_endpoints`: trash and restore a fork
  through `DELETE …/graphs/{fork}` and `POST …/graphs/{fork}/restore`, and move its parent. Its
  settings change on the parent. Set-primary on one is **409** `fork_not_primary`.
- **Data-source lists leave forks out unless asked**: the workspace's list (pass `includeForks=true`),
  the data sources in workspace answers, the workspace's default source and its last-source count.
  The trash always does: a fork comes back with its graph.
- **Set `GRAPHVER_DROP_FORK_COPIES=true` after the rollout**, once every pod runs this release, to
  free the memory of the FalkorDB copies earlier releases made of forks (`<parent key>__fork_<id>`).
  The versioning worker's reaper then drops each copy that is the fork's own and that nothing else
  projects into or reads, and clears the fork's pin. Until then the copies stay, neither read nor
  projected; a pod on an earlier release still reads them, which is why it is off by default.
- **New settings**: `GRAPHVER_FORK_REWIND_MAX` (200,000), `GRAPHVER_FORK_REWIND_WARN` (50,000) and
  `GRAPHVER_OVERLAY_CACHE_ENTRIES` (400,000 entries for every overlay delta a process keeps, drafts'
  included). An entry holds about 1.2 KB, so the default holds under 512 MB in each web process;
  lower it where a process has less to spare. An evicted delta is built again on its next read, 2 to
  6 s at 50,000 to 145,000 entries.

### Known limitations

- **No screen builds a view on a fork.** The view wizard lists the workspace's data sources, which
  leave forks out, so the canvas strip shows only on a view on a fork made through the API.
- **The conflict resolver speaks of a pull** on Update from parent ("Review changes from main",
  "Merge with resolutions"), and shows a `structure` conflict as a whole-entity choice without its
  `reason`.
- **Update from parent cascades edges, not containment.** A node the fork made inside a container
  its parent deleted stays, at the top level, as a draft's pull leaves one.
- **A large fork merge holds its commit's Merkle tree in memory**, as a draft's paged publish does:
  paging bounds what it holds of the review, not that. A review of 100,000 changes merges in about
  19 s at a peak near 300 MB; 160 MB with the tree left unset.
- **A fork's own changes are not searchable.** Deep search on a fork answers from its root's
  published graph, and native queries are unavailable on it.
- **A listing of a fork serves every node the fork created that it lists**, on its first page, as a
  draft's does, loading each for every request: an unfiltered listing of a fork that created 12,500
  nodes serves all of them, in 0.75 s each time, and so does the top level of a fork that created
  many nodes there.
- **Each root commit costs CPU in each process reading a fork**: its patch set is indexed again on
  the next read, 1.3 to 2 s at 145,000 entries; each fork commit builds it again.
- **A trace on a fork follows its root's later flows**, as a draft's follows main's.
- **A customer key's outside changes show on a fork**, as on a draft (`externalDrift`).
- **A fork far behind its parent reads from Postgres.** Past `GRAPHVER_FORK_REWIND_MAX` entities
  changed on either side since they parted, its reads are slower and search does not reach it, until
  it takes its parent's newer commits.

## [Unreleased] — Forks: merged right, and costing what changes in them

A fork can be reviewed into its parent again and again, each review merging what the fork changed
since the last one, as git merges from the last merged commit. Forking, working on a fork and
reviewing it now cost what changes in the fork, not the graph: on a parent of millions, each of
them used to load every entity of it.

### Fixed

- **A fork's second review no longer proposes again what the parent undid, nor calls the parent's
  own changes conflicts.** Every review of a fork merged from the fork point, so after a first one
  merged, a change the parent took and then undid came back in the next, and a field only the
  parent had changed since was a conflict. Each merge now records the fork's head it took, and the
  next review merges from the fork's state there.
- **A fork's review merged from the review screen keeps the parent's rules.** The parent's
  containment and ontology rules were dropped on the way from the merge-request route to the fork's
  merge; they were applied only through the fork's own merge route.
- **A fork's review refused for conflicts stays marked so**: the mark was rolled back with the
  refusal. **One that changes nothing is recorded** as merged by whom and when. **One merged twice
  at once merges once**: it is read again under the parent's lock.
- **A fork's preview and diff count what its merge writes.** The edges a merge takes with a deleted
  node — the parent's onto a node the fork deleted, the fork's onto one the parent deleted — were
  missing from both.

### Changed

- **Forking no longer hashes the whole parent**, under its lock. The fork point carries the
  fingerprint the parent stored at its head, and a commit on a fork carries none, as a draft's
  doesn't (`merkle_root` is `null`): every commit on a fork used to hash its whole state.
- **A fork's drafts read only what they change.** Saving to a draft on a fork, its preview, pull
  latest, publish, overlay and diffs, and a revert or restore of the fork's `main`, read the parent's
  whole state; they now read through to the parent for the entities they touch.
- **A fork's review reads only what the fork changed** since its last merged review: opening it, its
  preview, diff and summary, and its merge, which held three whole states under the parent's lock.

### Upgrading

- **Run the migrations.** `20261030_1000_gv_mr_merged_seq` (graphver: `merge_requests.merged_source_seq`)
  follows `20261029_1100_drafts_policy`. It fills in, for each fork review merged before it, the
  fork's head its merge took, so a fork merged before the upgrade merges from there next time. With a
  separate `GRAPHVER_DB_URL` the versioning worker adds it on start.
- `merkle_root` is `null` on a fork's commits after its fork point.

### Known limitations

- **A fork's review is merged inside the request**, holding what the fork changed since its last
  merged review (about 1.5 KB a change): a draft that large is published by a job on the versioning
  worker, a fork's review is not. Review a busy fork often — each review merges only what changed since
  the last.
- **A fork of a FalkorDB-backed graph still gets a FalkorDB copy of it**, projected whole: forking a
  graph of millions loads every entity of it into the projection worker. Nothing reads that copy (a fork
  is read from Postgres); whether forks get one at all is an open decision.
- **Forks have no screens**: forking, opening a fork's review and merging it are API calls.

---

## [Unreleased] — Versioning with hundreds of people at once

Sized for about 300 people on about 50 versioned graphs, 20 of them editing one graph at once: the
versioning worker's transfer lane — imports, exports and queued publishes — is shared fairly and
can be watched and scaled on its queue, and a load test puts that collaboration under load.

### Changed

- **A waiting publish runs next.** A queued publish, or a review's merge, holds its draft closed until
  it lands and its person is waiting on it; it queued behind every older import and export. It now
  runs right after package inspections.
- **The transfer lane is shared between colleagues.** Beside each workspace's share, a worker now
  prefers someone running fewer than `GRAPHVER_JOBS_PER_USER` (1) jobs, then whoever runs fewest, so
  one person's ten large imports no longer hold a colleague's export back. Both shares are soft: when
  every waiting job is at one, the oldest still runs.
- **The job lanes' queues are metrics.** `/api/v1/metrics` reports, per lane, the jobs running, the
  jobs waiting and how long the oldest has waited (`versioning_jobs_running`,
  `versioning_jobs_claimable`, `versioning_jobs_oldest_claimable_seconds`). The Helm chart can scale
  the transfer lane on them with KEDA (`services.versioning.transfer.autoscaling.keda`, off by default).
- **A script whose import is too large for one request is told how to send it**: the 413 names
  NDJSON and CSV, and uploading in parts, as the uploads API does.

### Fixed

- **A job queued behind busy transfer workers waits its turn.** One queued for
  `GRAPHVER_TRANSFER_QUEUE_TIMEOUT_SECS` (6 hours) was failed with a message blaming a stopped worker,
  even while the lane was busy with other jobs. It now times out only when nothing on the lane
  started or ran for that whole time.
- **A large draft behind main is refused before its publish is queued** (409 `not_up_to_date`, as a
  publish inside the request is), instead of being closed for a job that then failed. The job still
  checks again: main can move while it waits.

### Added

- **A load test of people editing drafts together** (`loadtest/runners/versioning_collab.py`):
  editors open drafts, save, pull, poll and publish through the canvas's own endpoints, some on one
  hot graph, while the other users read published canvases. See `loadtest/README.md`. Run against
  the real API at 100 and 300 users on one machine, it found no error but shed load
  (`docs/SCALING_CONCURRENT_USERS.md` §10.4).

### Upgrading

- Nothing to do. The KEDA scaler is off unless enabled, and needs KEDA and a Prometheus that scrapes
  viz-service.

### Known limitations

- **An API process serves about 100 requests a second** of the collaboration load test's mix, then
  sheds with 429: size viz-service's processes by it (§10.4).
- **A hot graph got 2 concurrent reads per API process** once many graphs were in use (each graph's
  reserved share, `PROVIDER_SOURCE_RESERVED`), and its users' reads past that were shed and retried.
  That was measured before the admission change in the next section, which holds room back only for
  data sources being read.

---

## [Unreleased] — Graph reads: a busy data source takes what idle ones leave, and one with no ontology reads flat

### Fixed

- **A busy data source is no longer held to its reserve by neighbours nobody is reading.** Each
  web process admits a limited number of graph reads at once (16 by default) and keeps a reserve
  (2) for every data source. A source past its reserve was admitted only while the room left
  covered the reserve of every other source the process had read in the last minute, whether or
  not anyone was still reading it. With seven or more other graphs read in that minute, a busy
  graph got only its own 2 reads per process while every other one sat idle. In a load test at
  100 users, this shed 13,921 of 42,472 requests (429s the canvas retries). Room is now held back
  only for neighbours that are reading — a request in flight, or one that started or finished in
  the last 1.5 s — and only the part of their reserve they are not using, plus one reserve for a
  source nobody was reading, which still gets in at once. A source below its reserve is still
  never refused for its share, and the process ceiling is unchanged.
- **A data source with no ontology assigned reads flat instead of failing.** The canvas's node read
  (`POST …/graph/nodes/query`) answered 500 for such a source: with nothing to classify containment,
  the graph store's containment set was left unset, and the reads that count an item's children
  failed on it. The set is now configured empty, as when the ontology service is unreachable: no
  item has children, and the node read says why in a header, `X-Graph-Notice: No ontology is
  assigned to this data source. Assign one to see its hierarchy.` The canvas does not show it yet.
  Another data source reading the same graph with an ontology keeps its hierarchy: an empty set
  never replaces one already configured on the graph store's shared connection.
  The source's top level, which answered 400 ("Ontology configuration error"), now lists every
  item. With an ontology assigned nothing changes, and a connection or credential error answers as
  before.

### Changed

- **A data source alone on a process takes the ceiling less one reserve** (14 of 16 by default),
  where it took all 16. The reserve kept back is what lets a second data source in at once.

### Upgrading

- `GRAPH_SOURCE_RECENT_SECS` is no longer read. `GRAPH_SOURCE_HOLD_SECS` (default `1.5`) replaces
  it: how long a data source keeps its reserve after its last request started or finished. Drop
  the old one if you set it; giving the new one its value (60) would hold every neighbour's reserve
  for a minute again.

---

## [Unreleased] — Versioning at millions of entities

On a graph of millions of entities, everyday work on drafts no longer reads the whole graph, and
a publish, its projection and a rebuild hold a page of the graph at a time instead of all of it.
Measured on a graph of 300,000 nodes and 300,000 edges (the numbers in
`docs/versioning/09-scale-limits-and-roadmap.md` §2): publishing it took 369 MB of the worker where
the same publish of a third of it took 436 MB; projecting it 182 MB instead of 956 MB; rebuilding
it 209 MB instead of 1,653 MB. At 1,000,000 nodes and 1,000,000 edges every step stayed under
400 MB: import 197 MB, publish 399 MB, projection 206 MB, rebuild 216 MB, export 166 MB.

### Added

- **A weekly CI job runs a graph of a million nodes and a million edges end to end**
  (`.github/workflows/versioning-scale.yml`; on demand at any size, and on a pull request that changes
  `backend/scripts/bench_versioning.py`). It imports, publishes, projects, rebuilds and exports the
  graph, and fails when a step does not complete, passes its memory ceiling or leaves FalkorDB and
  Postgres disagreeing. `docs/versioning/09-scale-limits-and-roadmap.md` §2 has what it measured,
  what 10 million would take, and how to measure at your own size.

### Changed

- **Saves, pulls, previews and reviews read only what changed.** Every save in a draft read the
  whole graph's state to find the touched entities' current values; Pull latest, the publish
  dialog's preview and a review's open, preview, diff and summary each ran a three-way merge of the
  whole graph. Each now reads the entities its change touches, and the edges and containers its
  checks and views need around them.
- **A graph's schema read from Postgres is counted there.** The schema panel and the insights
  collector, reading `main` from Postgres (a graph with no FalkorDB key always does, any graph
  until its projection catches up with a publish), counted every entity in the web process; they
  are now counted in Postgres, once per commit.
- **A publish of more than 200,000 changes goes a page at a time** (`GRAPHVER_SQUASH_PAGED_ABOVE`,
  `GRAPHVER_SQUASH_PAGE`): still one commit in one transaction, with the same gates and the same
  result, so a draft of millions can be published by the 4 GiB transfer worker. Above 1,000,000
  changes the commit's Merkle fingerprint is left unset, as an enable that large leaves its own.
- **A projection window of more than 200,000 rows is written a page at a time**
  (`GRAPHVER_PROJECTION_PAGED_ABOVE`, `GRAPHVER_PROJECTION_PAGE`), nodes before edges; its
  summaries go to the aggregation job.
- **A full reconcile of more than 500,000 entities goes a page at a time**
  (`GRAPHVER_PROJECTION_RECONCILE_STREAMED_ABOVE`): a first seed, a rebuild, a reseed after a lost
  key and the heal after a count mismatch, so a graph of millions can recover from losing its key.
  Its summaries are rebuilt by the aggregation job rather than moved inline.
- **A projection window too large to maintain summaries for inline is handed to the aggregation
  job before it is read**, rather than after reading every edge of it.

### Fixed

- **Moving an edge, and putting a new one where it was, is no longer refused as a duplicate** — in
  one save, or published from a draft that did it in two. Likewise moving a containment link off a
  child and giving the child a new parent in the same save, and the cycle check.
- **An edge re-pointed by a publish leaves no copy where it was in FalkorDB.** Its old relationship
  stayed beside the new one: in a key the platform created, the projection then counted it as written
  outside history and held every later publish back from FalkorDB until a rebuild; in a customer's
  key it was flagged as an outside change. The old one is now deleted, as a deleted edge's is.

### Upgrading

- Nothing to do. Every threshold above is an environment setting with a default; below them
  everything works as before.

### Known limitations

- See `docs/versioning/09-scale-limits-and-roadmap.md` §4.
- **A view's export holds the ids of the view's entities** (about 100 bytes each: about 1 GB for a
  10-million-entity view, within the transfer worker's 4 GiB).
- **A very large publish holds its graph's publish lock while it runs** (measured: 111 s for
  600,000 changes, 367 s for 2,000,000): other publishes to that graph wait, then answer 503
  `lock_busy`.
- **A graph with no FalkorDB key is read from Postgres**: listing its top-level entities and
  searching it are bounded by page, but a graph of millions belongs on a FalkorDB projection.

## [Unreleased] — Versioning: public and private drafts, a drafts and reviews policy, and working together

Drafts work like feature branches. A **public** draft is seen by everyone who can read its data
source, and changed by everyone who can edit it. A **private** draft is seen only by its owner, the
people added to it and the people on its review. A workspace sets where new drafts start, which
levels a draft may have, and who may approve and merge a review; a data source can set its own.
Nobody's unsaved work is lost when a draft changes level, members or hands. People see who else is
working on a draft and are told what became of the drafts they worked on.

### Added

- **Public and private drafts.** A draft opens at the level its data source's policy says
  (Public out of the box), or at the one asked for: the version switcher, **Manage all drafts**
  and **Start editing** offer both and disable a level the policy rules out. Drafts are listed by
  whose they are — yours, shared with you, public — each marked with its level, and Manage all
  drafts narrows to each. A public draft is written by everyone who can edit its data source; a
  private one by its owner and its editor and maintainer members.
- **Changing a draft's level** (its owner or a maintainer, in **Draft settings**, `POST
  …/branches/{id}/visibility`). Made private, the people it takes write access from have what they
  had staged committed first, each under their own name in the order they staged it; the dialog
  names them beforehand (`GET …/visibility-impact`). If some of it clashes with the draft, the
  level stays as it was and the dialog says whose edits clash (409 `staged_changes_unsaved`).
  Removing a member, or making them a viewer, saves what they staged the same way, where it used to
  be withdrawn unsaved.
- **A drafts and reviews policy** for the workspace (**Drafts and reviews** on the workspace page)
  and, per data source, over it (its **Versioning** tab): where new drafts start, which levels a
  draft may have (any, public only, private only), whether whoever opens a review may approve it,
  and whether they may merge it. Each setting is the level's own or taken from above; only a
  workspace admin changes them (`GET`/`PUT …/drafts-policy`, `…/data-sources/{id}/drafts-policy`),
  and each change is recorded in the activity log.
- **Handing a draft on** (`POST …/branches/{id}/transfer`): its owner hands it to someone else at
  any time, staying on as a maintainer unless they untick it; a workspace admin hands on a draft
  whose owner left the workspace (their account is gone or not active, or they no longer read its
  data sources). **Drafts whose owner left** on the workspace page lists them for admins
  (`GET …/drafts/owner-left`): their name, owner, level and status, never what they hold. The new
  owner must be an active person who can edit the workspace's data sources (422
  `ineligible_owner`).
- **Who else is on a draft.** The canvas bar names who saved into the draft you're on, and says
  when someone else saved into it since you caught up — "Bob saved 3 changes". With nothing unsaved
  it shows their changes at once; with unsaved edits it offers **Refresh**. The draft's poll
  (`GET …/freshness`) carries its head (`headCommitSeq`), its level, what you may do with it
  (`access`), and, given `?sinceSeq=`, what others saved since (`savedSince`, capped). `GET
  …/branches/{id}` names its contributors.
- **Inbox notices** for a draft's people (its owner, its members and whoever committed to it), never
  about their own doing: sent for review, published, discarded, made private (to those who lost
  it), and handed to you.
- **Every branch says what its reader may do with it** (`access` `{canRead, canWrite, canManage}`)
  on the list and the branch read, and every review what its reader may do with it (`viewerCan`
  `{approve, merge, approveReason, mergeReason}`). The canvas opens a draft you may not write
  read-only instead of taking edits its save would refuse, and a draft you may no longer read moves
  you to Published, saying why.

### Changed

- **Private drafts are private.** A private draft is read by its owner, its members and the people
  on its review only. Managing a workspace no longer opens everyone's private drafts, or their
  reviews.
- **The review policy decides self-approval and self-merge**, and "author" means whoever opened the
  review. By default they may approve and merge it, and the draft's owner may approve a review
  someone else opened. With self-approval off, the opener's approval is 403 `self_review`; with
  self-merge off, the opener's merge is 403 `self_merge` and publishing a draft directly is 409
  `review_required` (a direct publish is its publisher's own merge). A service account still never
  approves, and nobody approves through one they manage.
- **The reviewer picker** lists the caller too where they may approve what they open
  (`GET …/reviewers?dataSourceId=`).
- **Publishing a draft directly** needs its owner or a maintainer, at either level; anyone else who
  writes it asks for a review.

### Upgrading

- **Run the migrations.** Two follow `20261028_1000_gv_ps_unowned`: `20261029_1000_gv_branch_vis`
  (graphver: `branches.visibility`, two indexes) and `20261029_1100_drafts_policy` (management:
  nullable policy columns on workspaces and data sources). With a separate `GRAPHVER_DB_URL`, roll
  the workers before the API pods: the worker adds the column on start if the migration hasn't.
- **Existing drafts all become private**, and keep their members. Nothing becomes visible without
  its owner choosing. Member rows left on drafts that weren't shared are deleted.
- **New drafts are public by default.** To keep drafts private by default, set the workspace's
  **New drafts start** to Private; to stop public drafts, set **Drafts may be** to Private only.
- **Managers lose read access to other people's private drafts and their reviews** (404, the
  Reviews inbox included). To have someone merge a private draft's review, ask them to review it.
- **Self-approval is now allowed by default.** It used to be refused for both the author and the
  draft's owner; turn it off per workspace or data source to keep that.
- **API changes:**
  - `isShared` on `PATCH …/branches/{id}` answers 422 `is_shared_retired`; change the level with
    `POST …/visibility` and share a draft by adding members;
  - `shared` on create is deprecated (it opens a private draft);
  - branches gain `visibility` and `access`; `isShared` now means "public, or has members";
  - new refusals: 409 `private_drafts_disabled` / `public_drafts_disabled`, 409
    `staged_changes_unsaved`, 403 `self_merge`, 409 `review_required`, 422 `ineligible_owner`.
- **API keys** may read a branch (`GET …/branches/{id}`); they may not read or change a drafts
  policy, change a draft's level or owner, or list leavers' drafts.
- **A downgrade** turns public drafts into their owners' private drafts.

### Known limitations

- "Author" is whoever opened the review: with self-merge off, someone else can open a review of
  your draft and you can then merge it.
- Reviewers of a closed review can still read its draft, and a published draft's commits stay
  visible in history.
- Revert, restore and re-sync aren't covered by the self-merge policy; they already need publish.
- A closed draft can't be reopened.

---

## [Unreleased] — Versioning: summaries for version-controlled graphs

### Fixed

- **A version-controlled graph gets its connection summaries built.** The canvas said
  "Connections between collapsed items haven't been summarised for this source yet" on a
  version-controlled data source whose graph no summaries build had ever covered, and kept saying
  it: nothing ever started one. Reads never start a build, the reconciliation sweep leaves a
  version-controlled source to its projector, and the projector only adjusts summaries a build has
  laid down. A blank model made where the web tier hands summaries to the control plane (Compose
  and Kubernetes) never had its first build queued at all. The versioning worker's liveness check
  now asks for the first build of any such graph, once per commit, so the banner clears on its own
  once the build has run, for graphs already in this state too. A data source whose summaries are
  kept in a dedicated graph, or whose ontology has no lineage, is left as it was.

---

## [Unreleased] — Versioning: enabling version control on a graph that already exists

Fixes for what went wrong after enabling version control on a FalkorDB graph that already existed,
which other tools may keep writing to. They cover how the graph spells its types and names its items,
ids that an item and a connection share, writes made outside version control, and the background
jobs around such a graph.

### Fixed

- **A graph that spells its types its own way keeps that spelling.** When a graph's labels differ
  from the ontology's spelling only in case (`:table` for a declared `Table`, `:flows_to` for
  `FLOWS_TO`), enabling version control now records the graph's own spelling, and every publish
  writes and matches it. Before, the first publish after enabling added a second `:Table` copy of
  each node it changed, its check then found "extra entities", and the projection stayed behind
  from then on, so views read from Postgres. Version history keeps the ontology's spelling. A graph
  that spells one type two ways (`table` and `TABLE`) now stops the enable with a message saying so:
  give each type one spelling in the graph, then start over. A graph enabled before this release has
  no recorded spelling: its next publish reads it from the graph and records it. If earlier
  publishes left `:Table` copies beside the graph's `:table` nodes, the projection is held back with
  a message naming both spellings, and nothing is written until one is left; before, such a graph's
  copies would now have been published, and the heal relabelled every `:table` node `:Table`.
  Bringing changes into history records the spelling of the types it brings in, refuses a type the
  graph spells two ways (409 `spelled_two_ways`), and keeps history's casing of a type the ontology
  has since re-cased.
- **A graph that names its items by another property is copied whole.** On a data source whose
  identity property isn't `urn` (an `id`, say), enabling version control copied nothing and still
  finished green: the copy read `urn` alone, and the screen said the items "don't appear anywhere
  in this app", which wasn't true. The enable now stamps `urn` from the identity property first,
  with `urnSource`, as the lineage summaries' conformance step does, so every item is copied, even
  where those summaries are dedicated and their step leaves the graph alone. The stamps stay on
  the graph after **Give up**, and the enable screen now says so instead of "not touched". An item
  with no identifier at all now stops the enable before anything is copied, with the count; before,
  it was left out and the copy went ahead.
- **An edge whose id is also an item's is changed and deleted as itself.** Items and connections
  share one id space, so enabling version control gives such a connection the id `edge:<id>` in
  history, while the graph keeps `<id>`. Deleting it left it in FalkorDB, and the projection then
  stayed behind for good ("extra entities"). Changing it overwrote the graph's own id. And deleting
  connection `<id>` from the canvas deleted the *item* `<id>` instead. Now the graph's own id is
  kept, the delete finds it by either id, and an update or delete of `<id>` acts on the connection
  it names. An id that names only an item is refused (422 `invalid_patch`). On `/graph/changes` the
  ids are matched only once the draft is found writable by the caller and a retry answered: a
  retry of such a delete answers as its first attempt did, `main` answers 409
  `main_write_forbidden` (it answered 500 with a connection op), and someone else's private draft
  tells nothing of what it holds.
- **Something else writing to the graph no longer stops publishing.** On a graph enabled in place,
  another writer (an ETL) may keep writing. The first publish after that counted "extra entities"
  and held the projection back for good. Views then fell back to Postgres, which holds neither the
  ETL's data nor the lineage summaries. And the message said to enable version control again,
  which only answers "already enabled". Now a publish into the customer's own graph keeps what
  history doesn't hold, goes out, and records how much (`externalDrift` on the watermark). Rebuild
  and the automatic heal no longer delete what history doesn't hold: they used to delete up to half
  of the graph, and every duplicate copy. An edit no longer strips a property history never held.
  In a graph the platform created, a held-back publish now says Rebuild replaces it with what
  history holds.
- **Bringing changes into history reads the graph.** `POST /graph/resync` read whatever served
  views at the time, which for a projection behind main is Postgres itself, so it brought nothing
  in. On a graph the projector writes, a read also came back with the graph's own spelling of each
  type and the empty fields the projector fills in, so every node it had written read as changed. It
  now reads the data source's FalkorDB graph through the projection's pin, only while it holds main,
  stamps `urn` first as the enable does, and reads it whole as the enable reads it. Only what was
  written outside history comes in, as one commit, and **nothing is deleted from history**. Then the
  `externalDrift` flag clears, and the lineage summaries are rebuilt. Before, it also read a graph
  being moved, or one a failed rebuild had left partly written, and took what was missing for
  deleted; and its reader stopped at the first page a node without a `urn` shortened, failed with
  500 on a relationship to such a node, and brought in the summaries' own rollups and nodes. It
  answers 409 `not_ready` while the projection is behind main, evicted, being rebuilt or moved, and
  409 `platform_copy` on a graph the platform created, which nothing else writes to. A loader's
  change notification flags only a customer's own graph, and bringing changes in clears only the
  flag it began under: one that arrives while it reads stays.
- **The Versioning tab says what the graph holds that history doesn't.** Its fast read layer card
  has a **Not in history** row: how many items and connections, or that a writer reported a change.
  People who can publish get **Bring into history** beside it. On a customer's graph, the Rebuild
  confirmation said "No data is lost", but Rebuild deleted what history didn't hold. It now says
  that items' fields go back to their values in history and that nothing else is removed.
- **Changes made outside version control refresh what views read.** The reconciliation sweep
  marked a versioned source "managed" and took on its new counts without acting, so an ETL's writes
  to the graph showed only once each cached read expired, after up to an hour (seven days for some
  content caches). The sweep now refreshes a versioned source's read caches when its counts move. A
  change signal on a versioned source (`/refresh` at `auto`, `/source-changed`) used to mark it
  stale and queue an aggregation rebuild, although the projection maintains its rollups and the
  docs said such a signal had no effect. It now refreshes the caches, clears the stale marker and
  queues nothing. When a loader or connector says it wrote (origin `script` or `connector`, and
  `/source-changed`, which connectors call), the graph is flagged as holding changes not in
  history, even for a property edit, which no count shows: the writer's word is taken before the
  change check, which such an edit passes unseen.
- **A paused or failed enable no longer switches off change detection.** From the moment "Enable
  version control" was queued, the reconciliation sweep treated the data source as versioned: it
  marked it "managed" and took on every change without acting. That held while the enable was
  pending, paused for a decision or failed, and for up to ten minutes after it was given up. Now only
  a source whose enable has finished is treated so. The sweep reads that list on every tick, and
  giving up clears it at once.
- **One FalkorDB graph is one versioned graph, however it is reached.** Two provider rows for the
  same server, or the default instance named both ways, could each claim the same graph for a
  different versioned graph, and both then wrote into it. A claim now compares servers, not provider
  ids, and two claims that race for a graph's name wait for each other. A sentinel or cluster
  provider is the server its topology names, not the host it leaves blank: two clusters no longer
  read as one, so one's graph name no longer refuses the other's. `POST /graphs` answers 409
  `graph_key_in_use`; it answered 409 `integrity`, or 500 when two raced.
- **Dedicated lineage summaries are rebuilt after a publish.** For a data source whose summaries
  live in a graph of their own (dedicated mode), a publish that changed lineage or containment never
  refreshed them: the projector writes none there and handed nothing on. Such a publish now marks
  them stale and queues their rebuild in dedicated mode. A change signal on such a source marks and
  rebuilds them as for any source, instead of clearing that mark while the rebuild waits. A
  dedicated rebuild is compared afterwards against the graph as it was when it started, so a
  publish made while it ran, whose own rebuild it turned away, is rebuilt for next.
- **Eviction keeps a graph something else reads.** Freeing memory could drop a platform copy that
  another data source or a catalog entry also read, or one whose readers could not be checked.
  Eviction now skips it and frees the next coldest graph instead.

### Upgrading

- Run `20261028_1000_gv_ps_unowned` after `20261018_1200_gv_lifecycle`; it is the new head. It
  adds two nullable JSONB columns to `graphver.projection_state`: `physical_types`, a customer
  graph's own spelling of its types, and `external_drift`, what was written to it outside history.
  No rewrite; it waits at most 5 s for the table's lock. With a separate `GRAPHVER_DB_URL`, the
  versioning worker adds them when it starts, so start the workers on this release before the API
  pods, as for Stage 2. Downgrading drops both and logs how many graphs had each.
- **What API callers see change.**
  - `POST /graphs` answers 409 `graph_key_in_use` where it answered `integrity`.
  - `POST /graph/resync` reads the data source's own graph, and answers 409 `not_ready` while the
    projection is behind main, evicted, being rebuilt or moved, 409 `platform_copy` on a graph the
    platform created, and 503 `graph_unavailable` without a graph server. It deletes nothing from
    history and no longer takes `force` or `allowMassDelete`.
  - A change signal on a versioned source (`/refresh` at `auto`, `/source-changed`) returns no
    `jobId`: it queues no rebuild. `/source-changed` records its signal with origin `connector`.
  - The watermark gains `externalDrift`.

### Known limitations

- A publish into a customer's graph checks that its own writes landed and counts the rest. A writer
  that removes items history holds while adding as many of its own leaves the counts level: the
  publish goes out, views read the graph without those items, and nothing is flagged. **Check
  sync** lists the missing items, though relationships only by count, and **Rebuild** writes them
  back. Bringing changes into history deletes nothing, so history keeps them.
- Another writer's edit to a field history also holds is overwritten when the platform next writes
  that item: a publish that changes it, or a Rebuild. Such an edit is flagged only when it changes a
  count, or when its writer says it wrote (origin `script` or `connector`, or `/source-changed`).
- On a customer's graph a fresh projection holds at least main. Views and drafts read the other
  writers' data with it; diffs and reads as of a commit come from Postgres, which holds history
  alone.
- Between bringing changes into history and the rebuild it queues, the lineage summaries can count
  the relationships brought in twice.
- Bringing changes into history reads the whole graph, so the re-sync size limit applies
  (`GRAPHVER_RESYNC_MAX_ENTITIES`; above it, 422 `graph_too_large_to_sync`).

---

## [Unreleased] — Versioning Stage 2: people stop overwriting each other

### Added

**See which versioned graph writes into which FalkorDB key.** Admin → Infrastructure has a
Versioned graphs table (`GET /api/v1/admin/versioning/graphs`, `system:admin`): every live
versioned graph, forks and orphans included, with its provider, key, whether the platform owns the
key, its projection status and lag, and the old keys a move is still retiring. It filters by
provider, status, workspace, kind (`main`, `fork`, `orphan`) and a search over ids, keys and
labels, and pages with `nextCursor`. Each row has Rebuild and Check sync; a data source's own
graph has Open source, a fork has Delete, and a platform copy whose data source still exists has
Move…. The Graph store page marks each key a versioned
graph writes into as Versioned or Fork, Platform copy or Customer graph, with its status and lag,
instead of listing a fork's key as unregistered, and says so when the versioning store could not
be read. Each FalkorDB provider card on Admin → Infrastructure counts the versioned graphs it hosts
and their size.

**Every viewer sees where a graph lives and how its projection is doing.** `GET
…/graphs/{gid}/watermark` adds `projectionKey`, `providerId`, `providerName`, `owned`, `epoch`,
`failedAttempts`, `nextRetryAt`, `livenessError` and `readRoute`. A projection card on the data
source's Version control tab and in Data health shows the provider, the key, Platform copy or
Customer graph, the node, shard and memory, and the retry backoff; Data health is open to every
viewer, with Check sync and Rebuild for managers. `GET /api/v1/admin/graph-store/placement` and
`/placements` take `graphId` / `graphIds`, so a fork's own key is placed. The canvas says when
Published is read from Postgres (catching up, retrying a failed pass, or unloaded); on a draft it
always says which store serves it, with the draft overlay.

**Reseed a provider, and move a graph, from Admin → Infrastructure.** Each FalkorDB provider card
has Reseed from Postgres; its confirm first asks `POST /api/v1/admin/versioning/watermarks/reset`
with `dryRun: true` how many graphs it would reseed (`graphsToReset`; not recorded). A reset graph
reads `reseeding`, a new projection `status`, instead of failed until its next pass. The Move…
dialog lists the active FalkorDB providers, says what a move costs before it runs, takes an
optional key, moves a graph back onto a key it is still retiring in one click, and turns each
refusal into what to do about it.

**Pause editing of a graph.** The Version control tab turns amber and says "Editing is paused"
while a graph is frozen, and gives people with publish and manage a Pause editing / Resume editing
button (see Upgrading for the routes). On the canvas, a save refused because editing is paused
keeps its staged edits and is not resent later on its own, and starting to build on a paused graph
says editing is paused instead of doing nothing.

**Say why a data source is stuck in the trash.** Recently deleted shows "Blocked: N live forks" or
"Failed: <reason>" in place of the countdown, from the new `purgeState` (`none`, `queued`,
`failed`, `blocked`), `purgeReason` and `liveForks` on `GET …/data-sources/deleted`, where
`purging` now means queued or running only. A blocked row does not offer Delete permanently.

**Draft members and the review inbox.** A draft's settings list its members and their roles; its
owner and maintainers add, change and remove them, and only its owner switches it between Private
and Shared, after being told who will lose access. The review inbox lists every open review of
each data source, however many newer ones are merged or closed, and names a data source whose
reviews could not be read.

### Changed

**A private draft is written only by its owner.** Workspace managers can still open and read someone
else's private draft, but a save, stage, checkpoint, pull, import, publish or merge request on it
answers **403 `access_denied`** with code `not_draft_owner` `{branchId, owner}`, and discarding it,
renaming it or adding and removing its members answers 403 too. A shared draft keeps its members'
roles. Merging a review someone raised from their draft is unchanged. The canvas offers to copy the
refused edits to a new draft of your own.

**A shared draft is written by its members, and only its owner shares or un-shares it.** Its editors
write it, its maintainers also publish, abandon and manage its members, and a member through a group
now counts over HTTP, in the branch list too; a deleted group grants its ex-members nothing. Anyone
else, workspace managers included, is refused with **403 `access_denied`**, code
`not_owner_or_member` and the `required` role, where before some routes answered 500. When a group
decides and the groups can't be looked up, the answer is **503 `groups_unavailable`** (retry), never
a refusal; the branch list instead leaves out the drafts only a group would show. Making a draft
private removes its members, and sharing it again starts from none; an edit someone left staged and
may no longer make (removed, un-shared, out of the group) is withdrawn at the next checkpoint, so
the owner never commits or publishes it. Adding a member checks that they exist and can work in the
workspace (**422 `ineligible_member`**; a service account can't be added or given another role:
**409 `ineligible_member`**, reason `service_account`, as its access is the workspace roles on its
own page), and `GET …/members` now gives each member's `name` and your own `myRole`.

**A draft is read only by the people it is for:** its owner, workspace managers, members of a
shared draft, and the author and requested reviewers of any pull request raised from it, merged
or closed ones included. To anyone else, every read of it answers **404**,
exactly as for a branch that doesn't exist: a graph read with `?branchId=` naming it, its neighbors,
freshness, members, state, diffs, commit log, entity history, merge preview, view changes and
exports, where some of these answered 403 before. Imports into it are left out of the import list,
and the import job and its preview answer 404.

**Advancing the Published version needs `workspace:datasource:publish`.** Publishing a draft,
merging a review (draft or fork), reverting or restoring `main`, and a sync or `/graph/resync` now
need publish on top of manage, or answer **403** `{error: "missing_permission", permission}`
(an API key gets **403 `api_key_not_allowed`**, see Upgrading). `workspace_publisher`,
`workspace_data_engineer` and the admins hold it; `workspace_member` does not. The canvas disables
Publish now, Merge and the rollback actions for people without it, and says why.

**An approval is of what the reviewer saw.** Each approval records the draft's head. A content commit
on the draft after it makes it stale: the merge answers **409 `approval_required`** with that
reviewer in the new `stale` list, and the review shows them as still to approve. A pull that rewrote
none of the draft's own edits keeps approvals. The PR read gives the draft's head now
(`headCommitId`), and `POST …/approve` takes an optional `{expectedHeadCommitId}` and answers **409
`head_moved`** `{headCommitId}` when the draft has moved on. The review sends the head it loaded, and
on `head_moved` reloads and says the draft changed. A checkpoint that lands while an approval is
recorded is no longer counted as approved. The approval check now runs before the merge is computed,
and a merge large enough to run as a job is refused with `approval_required` before it is queued,
instead of closing the draft as publishing until the job fails. A PR's author and its draft's owner
can't approve it: **403 `access_denied`** with code `self_review`, and the review does not offer
them Approve. Nor can anyone who manages the service account that opened the PR or owns its draft,
or ever made a key for it, since a key outlives its maker's seat (`self_review` too), and a
service account never approves (**403 `access_denied`**, code
`person_required`).

**Reviewers can be asked when a draft goes for review, and after.** "Submit for review" has a
reviewer picker listing the workspace members who can approve (`GET …/versioning/reviewers`), never
a service account. `PATCH …/merge-requests/{pr}` and `PATCH …/pulls/{pr}` take `reviewers` and
re-judge the approval. Naming a service account as a reviewer, when raising a review or in either
PATCH, answers **403 `access_denied`**, code `person_required`. The review shows each reviewer as
approved, stale (the new `staleApprovedBy`) or still to approve, and offers Approve to the requested
reviewers only. The server also records an approval from another manager (a person) who is neither
the author nor the draft's owner, but only requested reviewers' approvals count toward the merge.
Approving a merged or closed review, or changing its reviewers, answers 404. Two reviewers approving
at the same moment are both recorded; before, one approval could overwrite the other. An approval or
edit of a review that another change holds past `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS` answers **503
`lock_busy`**.

**The idle-draft sweep leaves drafts that are still in use.** After `GRAPHVER_DRAFT_TTL_DAYS` idle,
a draft is abandoned only if it has no open review, no staged edits waiting for a checkpoint, and
its graph is not deleted or paused; the idle time starts again when editing resumes. Before, it
abandoned those too, closing the draft under its review and dropping the staged edits.

**Moving a graph provider to another server reseeds its versioned graphs, or says it did not.** Only
a change of server counts as a move: host, port, FalkorDB mode, sentinel master or nodes, cluster
nodes; new credentials, TLS settings, timeouts or a rename do not. A move that would reseed
versioned graphs on the provider answers **409 `versioned_graphs_pinned`** with those `graphs`, and
goes ahead when sent again with `?confirmReseed=true`. While a versioned graph on it is still being
enabled it answers **409 `versioned_graphs_bootstrapping`**, confirmed or not. Before, the edit
moved the graphs without a word, and their watermarks still described keys the new server did not
hold. The move also stops a full reseed already running on the old server from marking its graph
fresh. If the graphs still cannot be set to reseed after retries, the edit stays applied, the
request answers **503** telling the admin to run **Reseed from Postgres** on the provider (Admin →
Infrastructure), and the activity log records `reseedFailed`. Before, it answered 500, and sending
the edit again reseeded nothing.

**A provider that versioned graphs live on can't be deleted.** `DELETE /api/v1/admin/providers/{id}`
answers 409 while any versioned graph, trashed ones included, projects into the provider or a
projection move is still retiring a key on it, and while a data source uses it directly, as a blank
model's does; before, those did not count, and the delete took the blank model's data source with
it. The impact report lists those versioned graphs in `versionedGraphs` (trashed ones marked
"(in trash)"), and counts a blank model's workspace and views.

**One import per draft, and a publish waits for it.** An import onto a draft whose import is still
pending or running answers **409 `job_active`** `{jobId}` naming it, and so does retrying a failed
import while another runs on its draft; before, two imports interleaved their windows, and a
replace among them deleted what the other wrote. Publishing or merging a draft while an import is
pending or running on it answers the same 409, in the request or before a large one is queued,
and a queued publish checks again when it runs; before, it could squash a partial import onto the
Published version. An import that will never run holds nothing: one whose upload broke off over an
hour ago, or one no worker took within `GRAPHVER_TRANSFER_QUEUE_TIMEOUT_SECS`.

**A save lands once, on an open draft, and never directly in FalkorDB.** A save, stage, checkpoint,
pull or publish on a merged or abandoned draft answers **409 `branch_closed`** `{status, branchId}`,
where it answered 404 or landed on a draft that could never reach `main`. A save (`POST
/graph/changes`) or an import that names `main`, as `main` or by its id, answers **409
`main_write_forbidden`**; so does a write through a view route with `branchId=main`. A draft's
writers take turns, so a save during a pull or checkpoint is no longer reverted or overwritten by
it. While a large draft's publish is queued the draft reads `publishing` and refuses every other
write (`branch_closed`), so no save is left behind on a merged draft; a job that does not land hands
the draft back, at once after a refusal and within about a minute otherwise. `POST /graph/changes`
takes an `Idempotency-Key` header: a retry with the same key answers with the first save's commit
and lands nothing twice. Canvas and graph-route writes to a versioned graph commit to Postgres only,
and the projector carries them to FalkorDB; until it has, reads come from Postgres. A native
read-only query, which can read only FalkorDB, answers **503 `unavailable`** with `Retry-After`
until then, instead of rows that are old, partial or missing (an evicted graph).

### Upgrading

- Run the migrations this release adds, in this order (the first follows
  `20261024_1000_native_query`; the head is `20261018_1200_gv_lifecycle`):
  `20261017_1000_datasource_publish` on the management tables (the `workspace:datasource:publish`
  permission and the `workspace_publisher` role), then on the `graphver` schema
  `20261017_1500_gv_ps_keys` (one graph per FalkorDB key: a trashed graph that does not own a
  shared key loses its pin, logged; if graphs that are live or own the key still share one, it
  stops and names them: clear `projection_state.falkor_graph_name` on all but one of each, then run
  it again), `20261017_1550_gv_ps_fencing`, `20261017_1900_gv_commits_idem`,
  `20261017_1950_gv_ingest_active` (fails imports nothing will run, and a queued import that never
  started behind another on its draft; if two imports are still running on one draft it stops and
  names them: let them finish, or fail the stale ones, then run it again),
  `20261017_2000_gv_ps_reseeding`, `20261018_1000_gv_mr_approvals`,
  `20261018_1100_gv_ps_retired` and `20261018_1200_gv_lifecycle`. Each `gv_` one waits at most 5 s
  for a lock. Alembic runs them all against the management database; with a separate
  `GRAPHVER_DB_URL` the `gv_` ones find no graphver tables there and do nothing, and the versioning
  worker applies them to the graphver database when it starts. So start the versioning workers on
  this release before rolling the API pods: they select the new graphver columns
  (`graphs.lifecycle_*`, `merge_requests.approvals`, `projection_state.epoch`/`retired_keys`) on
  nearly every versioning request, reads included, and fail until those columns exist.
- With a separate `GRAPHVER_DB_URL`, each schema step at versioning-worker start waits at most 5 s
  for a lock. A step the code needs — the job type check, the projection fencing columns, the
  `reseeding` status, `merge_requests.approvals`, `projection_state.retired_keys` and the graph
  lifecycle columns — stops the worker when it fails, and its restart tries again; before, the
  worker started without it, and the writes or reads that need it failed until a restart. The
  lifecycle step tries ten times for half a second each, so the graph reads queued behind it wait
  about half a second, not five. The other steps (the `import_rows` indexes, `uq_ps_key`,
  `uq_commits_idem`, `uq_jobs_ingest_active`) are skipped when they fail (a busy table, for one),
  logged, and tried again at the next start, as are `uq_ps_key` while graphs share a key and
  `uq_jobs_ingest_active` while two imports run on one draft. One import per draft holds without
  that index.
- A script or API key that writes into a teammate's private draft now gets 403. Have the owner share
  the draft and add the caller as an editor, or write into a draft the caller owns.
- A script or API key that reads a teammate's private draft without workspace manage now gets 404.
- Approvals given before `20261018_1000_gv_mr_approvals` have no recorded head and count as stale:
  their reviewers approve again before the merge.
- Members who published or merged with `workspace_member` now get 403. Grant them
  `workspace_publisher` (or `workspace_data_engineer`), or have them submit drafts for review.
- Sessions signed in before the upgrade may still publish until their access token refreshes (at
  most the access-token TTL); end those sessions if that matters. A custom role already named
  `workspace_publisher` keeps its grants and gains publish: rename it before upgrading.
- People without `workspace:datasource:publish` can no longer edit a versioned graph's `main`
  directly. The graph writes with no `branchId` (or `main`) — `POST /graph/nodes/create`,
  `POST /graph/edges`, `PATCH`/`DELETE /graph/edges/{id}`, `/graph/commands/batch`, `/graph/save` —
  and `POST …/bulk-ingest` answer **403** `{type: "access_denied", code: "publish_required",
  required: "workspace:datasource:publish"}` and write nothing. Edit in a draft (pass its
  `branchId`) and publish it or send it for review. An API key follows its owner — the person, or
  for a service account's `nxsat_…` key the service account, through its own workspace roles:
  existing keys whose owner lacks publish lose these direct writes to `main` and get the same 403.
  Grant the owner `workspace_publisher` (a service account gets it on its page under
  **Administration → Service accounts**), or have the script write to a draft. Drafts, and data
  sources without version control, are unaffected.
- A draft's maintainers can no longer change `isShared` (403 `not_draft_owner`); only its owner can.
- Making a draft private now removes its members. Member rows left on a private draft by an earlier
  un-share no longer grant anything, and are removed the next time the draft is shared.
- A refusal on a shared draft is now 403 `{code: "not_owner_or_member", required}`. A client that
  read only `message` keeps working.
- `POST …/members` checks who is added (422 `ineligible_member`), and a bad `role` or `subjectType`
  is now a 422 validation error, not a 404.
- An editor's queued publish of a shared draft is refused at request time (403, `required:
  "maintainer"`) instead of after its 202.
- API keys cannot hold `workspace:datasource:publish`, so a key can no longer publish, merge, revert,
  restore or sync: those routes are off the key surface and answer **403 `api_key_not_allowed`**. A
  key can still edit drafts and open reviews; a person with publish lands them. The routes this
  release adds for reviewers (`GET …/reviewers`), forks (list, delete, restore) and pausing editing
  are not open to keys either.
- A versioned graph pinned to a FalkorDB key now stays on it. The projection self-heal (after a
  publish, Rebuild, and the projection worker) re-points only a graph with no key or with the
  `gv_<id>` placeholder; before, it put any graph whose key differed from its data source's
  `graph_name` back on that name. A pinned key changes only by a projection move.
- Reads and rollups of a versioned data source now go to the FalkorDB key its graph projects into
  (`graphver.projection_state`), not the key the data source names. Nothing changes for a graph
  pinned to its data source's own key. A fork bound to a real data source now reads the fork's key,
  which the projector writes, instead of the data source's key, which it does not. A graph counts
  as versioned through the trash, so a moved graph that is trashed and restored reads its key again
  at once. Each read of a versioned source costs one more graphver lookup, and fails as unavailable
  if graphver is down (but see Known limitations).
- A platform admin can move a versioned graph's projection to another FalkorDB provider or key:
  `POST /api/v1/admin/versioning/graphs/{graphId}/projection/move {providerId, key?}`
  (`system:admin`; not open to API keys). Only keys the platform owns move: a graph still projecting
  into the customer's own graph answers **409 `projection_not_adopted`** with `reason:
  "customer_key"`. Reads come from Postgres
  until the new key catches up. The old key is dropped by the versioning worker's next pass once
  the new key has caught up to the head at the move and at least 15 minutes have passed since the
  move; until then a move back onto it is cheap. Deploy this release to every web and worker pod
  before using it: an older pod puts a moved graph back on its old key, or keeps reading the old
  key.
- The projection move also answers **409 `projection_not_adopted`** with `reason: "unpinned"` (the
  graph has no key of its own yet) or `"shared"` (`sharedWith` other data sources read the key);
  **409 `job_active`** while a rollup rebuild runs for the data source; **409 `graph_key_in_use`**
  when the target key already exists on the provider or another graph pins it; **409
  `bootstrapping`** while enabling version control is unfinished (running, or failed and not yet
  resumed or cancelled); **422 `invalid_target_key`** for a `key` that is none of: one of the
  graph's own platform keys, a key it is still retiring on that provider, or its current key;
  **422 `projection_mode_unsupported`** for a data source with a dedicated rollup graph; **422
  `provider_unsupported`** or **`provider_unreachable`**, or 403, for a provider the workspace can't
  use; **503 `provider_unreachable`** when the provider's keys can't be listed; and **503
  `lock_busy`**. Without a `key`, a move of a graph already on one of its own platform keys on that
  provider answers 200 with `changed: false`.
- An old key that a move left and that holds no marker of the projector's passes is dropped only
  if it is one of the graph's own `gvp_` keys (a reseed cut short). Any other such key is kept: the
  versioning worker logs "holds no projection marker of ours; kept" for it on every pass, the
  Versioned graphs inventory keeps showing it under the graph's key, and its provider can't be
  deleted. Check that nothing needs the key, then delete it on that provider (`GRAPH.DELETE <key>`);
  the next pass forgets it. Moving the graph back onto the key also clears it.
- A write to a versioned graph in the trash, or being purged, now answers **409
  `graph_not_writable`** `{state: "trashed" | "purging", reason, retryable: false}` instead of
  landing: saves (`/graph/changes`, node and edge writes, `/commands/batch` until one command has
  landed), opening, staging, checkpointing, pulling, publishing and merging a draft, revert, restore,
  bulk import, sync and resync, forking it, and creating an import or publish job. A queued publish
  fails and hands its draft back; a running import fails after its last committed window and
  resumes from there when retried after a restore. A save that already landed still answers with
  its commit. The same 409 with `state: "frozen"` refuses every such write to a graph whose editing
  is paused; it holds only once every web and versioning-worker pod runs this release.
- A publisher (`workspace:datasource:publish` and `manage`) pauses editing of a versioned graph with
  `POST …/graphs/{gid}/lifecycle/freeze` and resumes it with `…/lifecycle/unfreeze`, both
  `{expectedRev}` → `{graphId, state, rev}`. An `expectedRev` that is no longer the graph's
  `lifecycleRev` (on `/resolve`) answers **409 `version_conflict`** `{resource: "lifecycle",
  currentVersion}`; repeating the state the graph is in answers 200 and changes nothing. A freeze
  works while version control is turned off; an unfreeze does not. A freeze while the graph's
  version control is still being enabled answers **409 `integrity`** (let the enablement finish, or
  resume or cancel it, first). A freeze or unfreeze that can't get past the writes in flight within
  `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS` answers **503 `lock_busy`**; draft saves queue behind it rather
  than hold it off. A `lifecycle_state` this release does not know answers **409
  `graph_not_writable`** to every write, freeze and unfreeze included, and is never overwritten.
  Downgrading `20261018_1200_gv_lifecycle` resumes editing on every paused graph (it logs how many).
- Moving a data source to the trash, or restoring it, takes the same turn as a freeze: when the
  saves in flight on its graph keep it waiting past `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS` it answers
  **503 `lock_busy`** and changes nothing. Retry.
- A data source whose purge has completed can no longer be restored:
  `POST …/data-sources/{dsId}/restore` answers 409 and the trash lists it as not restorable; before,
  the restore answered 200 and handed back a data source whose version history was gone. A refused
  restore's 409 now names the failed purge's reason.
- `POST …/versioning/graphs/{gid}/forks` now needs `workspace:datasource:manage` (a reader gets
  403) and ignores a `dataSourceId` in the body: a fork always gets its own data source id. A graph
  has at most `GRAPHVER_MAX_FORKS_PER_GRAPH` (default `10`) live forks; one more, or restoring a fork
  past that, answers **409 `fork_limit`** `{limit}`. Forks in the trash do not count.
- Moving a data source to another workspace — directly, by accepting a transfer request, or by
  undoing a move (see "Move a data source to another workspace, with its views" below) — moves
  its versioned graph, its forks at any depth (those in the trash too) and their jobs with it,
  open drafts and review requests included; before, the history stayed in the old workspace and
  answered 404 in the new one. It changes nothing and answers **409** while any of their jobs is
  pending or running, or while turning on version control for the source failed and waits to be
  resumed or cancelled: `blocked`, naming it as the preview does, or `graph_busy` when it began
  after that check or a publish, sync or bulk ingest holds one of the graphs past
  `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS`. When the version store can't be reached it answers
  **503 `version_store_unavailable`**, also with nothing changed. Enabling version control,
  forking or starting a job during a move waits for it, then answers 404 if the graph has left
  the workspace.
- Starting an import or publish job waits for a freeze, trash, restore or purge being queued on
  the graph, and starting any import, export or publish job waits for a data-source move; past
  `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS` it answers **503 `lock_busy`** and creates nothing. A long
  publish, sync or bulk ingest does not hold a job start up.
- An import with no `branchId` opens its draft only when the import is accepted, so a refused one
  leaves no empty draft; the package import (`/packages/{id}/data`) opens its draft the same way.
  `POST …/imports` sent again with your own `idempotencyKey` answers with the import it started,
  with no second draft or job (see *Fixes for integrations*).
- Scripts that save or import into drafts: expect **409 `branch_closed`** `{status, branchId}` for a
  merged, abandoned or publishing draft, **409 `main_write_forbidden`** for `main` (by name or id)
  on `POST /graph/changes`, an import, or a view route's `branchId`, and 404 for an import onto
  another graph's branch. View, layout and library writes with a `branchId` answer the same 409s
  (and 403 for a draft you may not edit, 404 for one you cannot read or on another graph), where
  before they took any `branchId`; `PUT /views/{id}` keeps the stored layout and entity scope, so a
  draft's layout no longer reaches Published through it. Send an `Idempotency-Key` (at most 128
  characters) with `POST /graph/changes` and reuse it only to retry the same save: a reused key
  answers with the first save's result whatever the body, even after the draft has closed or editing
  was paused. CORS allows the header.
- `POST …/branches/{bid}/changes`, `…/commit` and `…/rebase` given `main`'s id answer **409
  `main_write_forbidden`**. Before, anyone with manage could stage and checkpoint on `main`: the
  commit skipped the publish permission and the graph lock, and `main`'s head did not count it; a
  pull of `main` answered 404. Scripts that staged on `main` write a draft and publish it, or, with
  publish, write `main` through the graph routes with no `branchId`.
- A write that waits longer than `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS` (default `5000`) for its graph,
  draft, lifecycle or move lock, or that loses every retry to concurrent writers, answers **503
  `lock_busy`** `{retryable: true}` with `Retry-After`; out of retries it answered 409 `integrity`
  before.
  Revert, restore, sync and bulk ingest now take the graph lock too. Node and edge writes answer the
  503, and the other refusals that carry their own status (403 draft roles, 409
  `graph_not_writable`, `branch_closed`, …), instead of `success: false`; an unfinished enablement,
  an ontology violation or a source without version control still answer `success: false`.
  `/graph/resync` answers an unfinished enablement or a merge conflict with 409 instead of 500.
- `/graph/commands/batch` answers 503 `lock_busy`, or 409 `graph_not_writable`, only while none of
  its commands has landed, so retrying the whole batch is safe then. Once one has, it answers 200:
  the busy command's result is `success: false` with a `lock_busy (retryable)` error, and every
  later command is skipped with "Skipped: graph busy; retry only the commands that did not
  succeed", even with `fail_fast: false`. Resend only those.
- A queued publish or merge that is refused when it runs (the graph busy, an import on the draft,
  groups that can't be read) fails with the answer the request would have given:
  `GET …/publish-jobs/{jobId}` answers 200 with `status: "failed"` and `error: {status: 503,
  detail: {type: "lock_busy" | "groups_unavailable", …}}` (or `{status: 409, detail: {type:
  "job_active", …}}`), and the draft is open again at once, to be published again.
- `POST …/bulk-ingest` seeds only an empty graph: on one with entities it answers **409
  `integrity`**. Use sync to update it.
- A graph write that omits `dataSourceId` now goes to the workspace's primary data source as an
  explicit one does. When the primary is versioned it commits to its versioned graph (`main`, or
  the draft named by `branchId`, which was ignored before) and needs publish for `main`, instead of
  writing FalkorDB directly. When the primary has no version control the write is refused ("Version
  control isn't enabled for this data source yet"), as with an explicit `dataSourceId`, unless
  `GRAPHVER_VERSIONED_WRITES=0`.
- Writes to a versioned graph never reach FalkorDB directly, so `GRAPHVER_VERSIONED_WRITES=0` now
  opts out only data sources without version control. An edge the graph's history does not hold is
  not found: `PATCH /graph/edges/{id}` answers `success: false` and `DELETE` answers 404.
- `GET …/graphs/{gid}/branches` lists open and publishing drafts by default; pass `status`
  (repeatable: `open`, `publishing`, `merged`, `abandoned`, `all`) for the closed ones. It lists
  `main` first, then drafts newest first, and pages with `cursor` instead of `offset` (an `offset`
  is now ignored, so a script paging with it reads the first page again): the next page's cursor
  comes in the `X-Next-Cursor` header, and a malformed one answers 422. A non-manager's page holds
  only the drafts they may read, filtered before the limit, so drafts they cannot see no longer push
  theirs off it. Each row carries `myRole`.
- `status=open` on the pull-request lists of a data source or view now means every review not yet
  merged or closed; before, it matched nothing.
- A provider edit that changes the server of a provider versioned graphs project into needs
  `?confirmReseed=true` (see Changed). `POST …/versioning/graphs` refuses a data source whose
  provider is not FalkorDB with **422 `provider_unsupported`**.
- A failed projection pass retries with backoff (`GRAPHVER_PROJECTION_RETRY_BASE_SECS`, default
  `5`, doubling to `GRAPHVER_PROJECTION_RETRY_MAX_SECS`, `900`). With
  `GRAPHVER_PROJECTION_WAIT_REPLICAS` (default `0`; the production-cluster overlay sets `1`) a pass
  counts only once that many replicas confirm it within `GRAPHVER_PROJECTION_WAIT_MS` (`2000`).
  Every `GRAPHVER_LIVENESS_SECS` (`60`, `0` turns it off) the projection lane checks each idle
  graph's key and reseeds one that was lost or restored behind its watermark.
- A replace import now refuses a file with rows it cannot apply (before any delete), and a
  view-scoped replace whose scope can't be read fails instead of deleting across the data source;
  rows of bare delimiters in a CSV are ignored.
- Enabling version control onto a FalkorDB key another versioned graph already uses answers **409
  `graph_key_in_use`**. Eviction unloads only keys the platform created, never a customer's own
  graph.
- Enabling version control now fails at its first step, before reading anything, on a FalkorDB
  server whose `RESULTSET_SIZE` is set. That setting drops every row past it without an error,
  and the stock `falkordb/falkordb` image ships it at `10000`. Through it, the copy missed items
  and failed as "the source changed", and a duplicate collapse could delete relationships it
  never saw. The job's error says so. Set `RESULTSET_SIZE -1` in the server's `FALKORDB_ARGS`
  (every compose, k8s and Helm file here already leaves it unlimited), then resume the job.

### Known limitations

- Deleting a fork does not queue behind the draft saves on it as a freeze or trash does: under a
  steady stream of saves it answers **503 `lock_busy`**. Restoring a fork waits for its parent's
  graph lock, so a publish, sync or bulk ingest on the parent that runs past
  `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS` makes it answer **503 `lock_busy`**. Retry.
- Deleting a data source permanently while its graph is busy answers 503 "The version store is
  unavailable, so this cannot be permanently deleted right now", not `lock_busy`. Retry.
- A web or worker process that has not read graphver's list of versioned sources since it started
  reads a versioned source from the data source's own key while graphver is down, which after a
  projection move is not where the graph's content is.

---

## [Unreleased] — Versioning Stage 1: a re-sync can no longer quietly undo people's work

### Added

**Delete a fork, and bring it back.** `DELETE …/versioning/graphs/{forkId}` moves a fork to the
trash and `POST …/versioning/graphs/{forkId}/restore` brings it back, both for anyone who may
manage the workspace's data sources. Its drafts and pull requests come back with it. A fork whose
pull request into its parent is open, or that has live forks of its own, is not deleted (**409**
`pull_request_exists`, `live_forks`), and a fork is not restored once its purge is queued or while
its parent is in the trash (**409** `fork_not_restorable`). `GET …/versioning/graphs/{graphId}/forks`
lists a graph's forks, those in the trash included, with when each one's undo window ends
(`GRAPHVER_PURGE_GRACE_DAYS`, 30 days). Once that window ends the reaper purges the fork, dropping
its own FalkorDB key and never its parent's. A data source's own graph is still deleted with its
data source (**409** `not_a_fork`). A data source's Versioning tab lists its graph's forks, with
Delete and Restore for those who may manage it, and the Versioned graphs inventory on Admin →
Infrastructure has Delete on each fork's row.

### Changed

**A re-sync refuses to undo curation.** A sync's merge base is `main` as it stood at the last import
or sync, so edits people published before that sync read, on the next one, as the source's old
values: the sync reverted them and deleted what people had created, without a conflict. Until the
source's own snapshot becomes the base, `POST …/versioning/graphs/{graphId}/sync` and
`POST /{ws}/graph/resync` answer **409 `curation_at_risk`** in that case, naming the newest such
commit in `lastHumanCommit`. A sync right after people's edits is still allowed, since those edits
are not yet in the base; the refusal starts with the sync after it.

**A re-sync refuses to delete most of a graph.** A sync deletes whatever its snapshot leaves out, so
a snapshot missing rows deletes them. A sync that would delete more than 500 entities and more than
5% of the graph answers **409 `mass_delete_blocked`** `{deletes, live, limit}` and changes nothing.

**Only a workspace admin can override.** `?force=true` passes the curation check and
`?allowMassDelete=true` the delete limit; each overrides only its own. The override is named in the
commit message, in the answer's `overrides` and, for `/graph/resync`, in the activity record.
Anyone else gets **403 `access_denied`** with code `needs_admin`, or 503 when the workspace's
grants can't be read.

### Upgrading

- A script that re-syncs a curated graph on a schedule now gets 409 from its second run on. API keys
  cannot hold `workspace:admin`, so a key cannot override: a workspace admin has to run that sync.
- The delete limit is set by `GRAPHVER_SYNC_DELETE_MAX_ABS` (default `500`) and
  `GRAPHVER_SYNC_DELETE_MAX_FRACTION` (default `0.05`, a fraction, not a percent).
- A fork in the trash no longer blocks its parent's permanent delete, unless forks of its own still
  read through it: it is purged with the parent, and can no longer be restored from then on. A purge
  that was refused for live forks is retried by the reaper once those forks are deleted. A parent's
  purge that meets the reaper already purging a fork under it waits for that purge instead of
  failing.

### Known limitations

- Once one sync has landed after any edit on `main`, every later sync of that graph needs a
  workspace admin's `force`, until the source snapshot becomes the merge base.
- On graphs under about 10,000 entities the 500-entity floor decides, so a truncated snapshot that
  deletes fewer than 500 entities still lands. A real removal of a large subtree needs
  `allowMassDelete`.
- A fork in the trash keeps its FalkorDB key until it is purged, and the topology page shows that
  key as unregistered meanwhile, as it does for a data source in the trash.

---

## [Unreleased] — New and renamed entities are named and keyed the way their source does it

### Added

- **An entity's details say how its data source identifies and names entities.** Under the
  URN, one line names the two properties: "Identified by `id` · named by `title`". Expanding it
  shows a card for each, and the drawer remembers that choice. A card shows the entity's value
  (the identifier's can be copied) and a pill saying where the setting comes from: this data
  source, the provider, the workspace, the platform default or the built-in default. Hovering the
  pill walks the whole lookup. The name property's card also says whether a rename carries it
  along (in step with the name) or leaves it (kept apart). With an edit not saved yet, the card
  says what the save will store, such as a name property that becomes the new name.
- **The Name input says what saving does to the name property** before you save: it changes too,
  it stays because it is kept apart from the name, or an empty one gets filled in.
- **The mapping setting says what the editor writes.** Wherever the identity and display-name
  properties are set (a data source, a provider, a workspace or the platform), the setting says
  that a new entity gets its URN as the identity property, and that the name property is kept in
  step with the name.

### Fixed

- **New entities get their name property.** An entity created in a versioned graph stored its name
  only as `displayName`, never under the property its source keeps names in. That property is
  `name`, unless the data source, its provider, its workspace or the platform maps it to another,
  such as `title`. This held however the entity was made: one at a time, a set in the Hierarchy
  Builder or Build mode, a duplicate, through the API, or by import. The Properties panel showed
  no `name`, and publishing wrote none to the graph. Each new entity now has it.
- **New entities get their identity property.** In a graph keyed by something other than `urn`
  (`id`, `identifier`, …), a new entity now carries that property too. It holds the entity's urn,
  so the source's key and the platform's always agree. A duplicate no longer keeps its original's.
- **A rename reaches the name property.** Renaming an entity changes its name property with it,
  and changing the name property renames it, as long as the two agree. A name kept deliberately
  apart from the display name is left alone, such as OpenMetadata's `customer_orders` beside
  `Customer Orders`.
- **Older entities catch up.** An entity saved before this change gets its missing name and
  identity properties the next time it is saved, whatever that save changes. A property someone
  deleted stays deleted.
- The entity editors no longer offer the mapped name or identity property as a field of its own.
  The Name input is the name property, and the platform assigns the identity property.
- **The Technical view no longer shows an entity's URN twice.** An entity with no name of its own
  showed its URN as its name and again underneath. It now shows it once.
- **A lineage trace row shows its identifier before its details load.** In the Technical view, a
  row whose details hadn't loaded yet showed nothing under its name. It now shows its URN.
- **`⌘/` (`Ctrl-/`) switches between Business and Technical names.** The command palette showed
  the shortcut, but nothing responded to it. It now works anywhere outside a text field. The
  palette and the top bar's toggle show it as your platform writes it: `⌘/` on a Mac, `Ctrl+/`
  elsewhere.

### Changed

- **The Technical view shows the same kind of identifier under every name.** On Context View rows,
  Graph cards and the entity drawer, Technical mode now shows the property the data source
  identifies entities by, such as `id`. That property is set on the data source, its provider or
  its workspace. A source that uses the platform's own key shows the URN, as does an entity with
  no value of its own. The view used to show the qualified name where a loader set one that
  differed from the name, and the URN everywhere else, so one column mixed paths with URNs.
  Hovering the line names the property, as in `id: ORD-000417`. The qualified name is still in
  the entity's details. The line still appears only in the Technical view.
- A rename shows as two changed fields in history and in the Changes tab: the display name and
  the name property.
- A draft rename now conflicts at publish with a re-sync of main that changed the same name
  property. It used to merge without asking.

### Known limitations

- A new entity's name property is its display name when it is first saved, even if it was set to
  something else before then. To keep the two apart, change the name property after saving.
- A mapping onto a field the platform owns (`qualifiedName`, `description`, …) is not kept in step.
- Changing a mapping doesn't rewrite existing entities. Each catches up on its next save.
- `POST /graph/save` writes nodes exactly as they are sent, without these properties.
- The identity property holds a urn string, so a source with numeric ids ends up with mixed types.
- A save answers with at most 500 entities. Past that, the canvas shows the new properties of the
  rest once each is opened again.

---

## [Unreleased] — Advanced Search reads on replicas, sized to the cluster

### Fixed

- **A search could take a master out of a Redis Cluster, and lose a write.** A read holds its
  graph, and a write that arrives meanwhile waits for it while the node answers nothing — the
  cluster's health checks included. Search statements could run for 45 s, and a third of them ran
  on a master. On a 3 masters × 2 replicas cluster with a 15 s `cluster-node-timeout`, a 25 s read
  on a master with a write 2 s in froze that master for 22.6 s: the cluster failed it over, and
  the write it had acknowledged was lost. Every read Advanced Search makes — the scan, counts,
  display-rule checks, exports, the property catalog, discovery, value pickers, name lookups and
  the Cypher console — now runs on a replica, where the same read leaves the master taking the
  write in 0.01 s. A search is no longer sent to the master for 10 s after a write either, which
  sent it there exactly while writes were landing.
- **A cluster could read as empty to a search.** A read that landed on a node without the graph
  answered "empty key", which the label lookup took to mean an empty graph: the search completed
  with 0 matches. It is now checked against the cluster first, and otherwise answered as busy and
  retried.

### Changed

- **A search statement on a cluster runs for up to two thirds of `cluster-node-timeout`** —
  10 s at the shipped 15 s — on a replica, whatever `DEEP_SEARCH_CHUNK_TIMEOUT_MS` says. Inside
  that, a replica held up by a write is never flagged failed. A search that needs longer runs as
  more statements and finishes as before. A part's last try is the same length (it was 94 s).
  With no replica to answer, the master takes the read for two fifths of the window, as a write
  does. On standalone and sentinel deployments the limits are unchanged; a sentinel deployment
  with replicas sends search reads to them too.
- **A query that runs as one statement stops at the same limit on a cluster.** A Cypher query in
  the console and a path search ("how does A reach B") can't be split, so they stop at 10 s on
  the shipped window (6 s on a master), whatever `NATIVE_QUERY_MAX_TIMEOUT_MS` (30 s) allows. A
  longer window gives them longer: 45000 allows 30 s.

### Upgrading

- Nothing is required. To allow longer statements, raise `--cluster-node-timeout` and
  `FALKORDB_CLUSTER_NODE_TIMEOUT_MS` together (30000 → 20 s, 45000 → 30 s), at the cost of a
  slower failover when a master really dies. More replicas per shard add search capacity. See
  [FalkorDB deployment](docs/FALKORDB_DEPLOYMENT.md#sizing--protection-parameters).
- `FALKORDB_MASTER_READ_SHARE` no longer applies to Advanced Search.

### Known limitations

- A part that can't be split and can't be read in the statement limit is left out sooner — at
  10 s rather than 94 s on the shipped window — and the count reads **at least *N***. A longer
  window gives it longer.
- Canvas reads keep their routing and their budgets — up to 15 s expanding a container, 30 s
  for the stats scans, 60 s for the top level — so on a cluster taking a steady stream of writes
  they can still hold a master up the same way. In a load test on a ~5M-entity graph (20 canvas
  users, a write a second, a core per node, no searches) canvas reads froze a master for 28–49 s
  and it was failed over, with and without this change. Bounding canvas reads is a change of its
  own.

---

## [Unreleased] — Every flow works: Edit in Code, Ask in every mode, undo, Back to results, recipes

### Fixed

- **The query card's header is there in every editor and every state.** An empty Form or
  Sentence used to replace the whole card with a landing panel — no Form · Sentence · Code ·
  Cypher switch, no Undo, no Run — so from an empty Form there was no way back to Sentence or
  Code. The card now opens on the Form under one header: the four editors as tabs, with **New**,
  **Save** and **Tag** beside them; below them **Entities** or **Connections**, Undo and Redo,
  **Auto** (a switch: on, the query runs as you edit) and **Run**. Narrow, the editors not chosen
  show their icons alone. An empty query starts with a filter, or a question in Sentence, under
  that header.
- **Edit in Code opens Code.** "Open in Code" on what the Form or the Sentence can't show — a
  group nested too deep, a number of edges in the Sentence — opened the Advanced drawer's
  Options, which can't edit the query. It now reads **Edit in Code** and opens Code mode with
  that part selected.
- **Within N hops is built in the Form and the Sentence.** Adding it inserted an empty list of
  URNs to fill in as JSON. It now has an editor: the entities by name, the direction, how many
  hops (up to 10), and which edges.
- **Inside Subtree picks its container by name, from anywhere in the View**, not only from what
  is loaded on the canvas.
- **Ask is there in Connections**, and its **Try** questions show in the Form as well as the
  Sentence. A question never adds to a connection; it replaces it.
- **⌘Z / Ctrl+Z undoes in the panel**, as the guide said it did, and ⌘⇧Z / Ctrl+Shift+Z redoes —
  except in a text field, which keeps its own. **Clear** is one more step: Undo brings the
  query back.
- **How it matches offers Back to results**, instead of needing Undo to get back.
- **The search box offers broader searches when nothing matches** — **Contains**, **Look in
  everything**, **Whole view** — and says what it looked for. It offered only narrower ones.
- **Recipes.** The empty card starts with one recipe per intent instead of the first five, so
  the quality checks show too. The documentation checks never showed: they waited for a
  `description` property, which discovery doesn't list (it is every entity's own field). They
  now show wherever their type does. A recipe that finds nothing in this View says **none in
  this view**.
- **Wording.** The relationship card reads **Related to…**, not "Connection", which is the
  edges search. "Orphan" reads **no lineage**. "a “owner” property" reads "an “owner”
  property". A finished search's time reads *8.6 s* or *1:23*, not *87146 ms*.

### Added

- **Ask reads more questions.**
  - Routes: `path from orders to revenue`, `how does orders reach revenue`, `how is orders
    connected to revenue`.
  - What lies between two places: `what flows from bronze to gold`, `connections between
    datasets and dashboards`. A word that names a layer reads as the layer, with chips for its
    other readings.
  - The words catalogs use — tables, columns, fields, reports, databases, pipelines, jobs — for
    the View's own types, when the View has them and none of its own goes by the word.
  - **Did you mean “datasets”?** for a misspelt type or tag.
  - A reading that finds nothing offers the fixes an empty answer does.
- **A Connections recipe**: *What flows from Bronze to Gold*, the lineage edges from the View's
  first layer to its second.
- **Telemetry: where a search came from and how it ended.** `graph.search` and
  `graph.search_miss` carry `source` and `outcome`; still no query text.
  - `source` is one of ask, recipe, library, results, right-click, property-manager or header,
    or else the editor: form, sentence or code. `studio` is set when Search Studio was open.
  - `outcome` is complete, atLeast, stopped, interrupted or failed. A failure's `reason` is
    the server's code or HTTP status.
  - Stopped, interrupted and failed searches are recorded now too, so **Searches that
    matched** counts a failed search as one that found nothing. A search resumed after a Stop
    reports again, marked `resumed`.

### Removed

- Code nothing in the app reached:
  - the template runner (`searchTemplates.ts`, `TemplateForm`);
  - `QueryChips` and `RunBar`;
  - the first builder (`PredicateBuilder`, its rows, reducer and leaf editors).
- `graph.search` events no longer carry `template`, which was always `__builder__`.

### Known limitations

- In the Sentence, **Number of edges…** still says **Edit in Code**; the Form edits it.
- A search's `source` is what last put the query in its shape: a recipe whose blank is filled
  in the Sentence reads as `sentence`.
- **Searches that matched** counts events, so a search stopped and then resumed counts twice.

---

## [Unreleased] — Resilient searches: big subtrees, outages, Stop and Resume

### Fixed

- **Searches inside a very large container finish.** A part of a search that couldn't be
  checked in time — everything under one entity, or a View's visible entities — failed the
  search. The panel asked again, the server planned the search from the start, and it failed
  the same way, again and again. Such a part is now split: an entity into itself and each of
  its children, the visible entities into halves. A part that can't be split (one entity and
  what's inside it, or one entity's edges) gets one last try at the longest time a request
  allows, 94 s. If that fails too, it is left out rather than failing the search: the count
  reads **at least *N***, and a note names what was left out. An export, and a View's property
  catalog, never leave a part out; they fail instead, as before.
- **A failed search isn't planned again on every poll.** The server forgot a failed search at
  once, so the panel's next poll started it over. It is now kept for 2 minutes: a poll for it
  gets the failure, and only a new run plans it again.
- **Outages keep a search's progress.** A graph store failing over, loading, with its queue full,
  or dropping the connection failed the whole search. Now the part being checked goes back in
  the queue and the search carries on where it was. A part that cuts the connection 5 times is
  left out, with a note, as above.
- **The cache Redis no longer takes the graph down with it.** A search keeps its progress in
  Redis. When that Redis didn't answer, the error counted against the graph's circuit breaker,
  which then refused every read on the data source. It now answers 503
  `SEARCH_STORE_UNAVAILABLE` with a `Retry-After`, the panel waits it out, and other reads carry
  on. A search also lets go of its progress when saving it fails, or, with the cache gone, as
  soon as the cache answers again, so the next poll can go on.
- **A route search that runs out of time** answers what it found, saying it ran out of time,
  instead of failing with a 504.
- **The panel waits out an outage.** A search, **Load more**, display-rule checks and rule
  counts gave up within seconds of a graph store that couldn't answer. They now ask again for up
  to 3 minutes, less often as they go (at most 15 s apart, or as long as the server asks), so
  "…retrying automatically" is now true. A search still unanswered then reads **Paused: the
  graph didn't answer for a few minutes**, with what it found so far and **Resume**, which goes
  on with the same scan. A search the server couldn't finish ends at once, with **Try again**.
- **Rule counts on a large View finish.** They stopped after 600 requests, about 10 minutes. They
  now go on for up to 30 minutes, letting the server count for its full 5 s per request after
  the first.
- **Load all doesn't start hundreds of scans.** Past the first thousand matches, every thousand
  more is a new scan of the View, so **Load all** on 200,000 matches started 200 of them. It now
  lists up to 10,000. Past that it offers **Export all *N***, which writes every match to a file
  in one pass.

### Added

- **Stop, and a clock.** A long search reads ***N* found · scanning 45% · 1:23**; after 20 s with
  nothing new it adds **The graph is busy — still working.** **Stop** ends it where it is and
  keeps what it found; **Resume** carries on without reading anything twice.
- **Try again** on a failed search's card runs it again as it is.
- A poll that brings nothing new waits longer before the next, from 0.5 s up to 5 s, and a
  background tab asks at most every 5 s.
- API: a rule count carries `lowerBound` when part of the View was left out, and a search's
  `countStatus` reads `lowerBound` then.

### Known limitations

- A stopped or paused search is held on the server for 15 minutes. **Resume** after that starts
  the scan over; the answer is the same, it just takes as long as the first time.
- A search only goes on while its tab is open.

---

## [Unreleased] — No wrong answers: busy graphs, large exports, silent failures and Ask

### Fixed

- **A busy graph no longer answers "0 matches".** When the graph was too busy to list its
  entity types, a search, a count, a Connections search or a route search finished with nothing
  found — and kept that answer for 15 minutes; name lookups remembered "not found", value
  suggestions called their empty list complete, and display rules tagged nothing. Each now says
  the graph is busy, and the panel asks again; what the graph store said itself (loading,
  failing over, not answering) reaches the panel as it was.
- **Large exports keep every row.** FalkorDB's stock image sends at most 10,000 rows in one
  reply (`RESULTSET_SIZE`) and cuts the rest without saying so. An export lost the rows past
  it; a search on a property kept raw (`propertiesRaw`) missed matches past it; and containers
  lost their **N matches inside** badges when a large part of the View's matches sat in more
  than 10,000 of them. Every such read now goes in pages of at most 10,000 rows. (Our own
  compose files set no cap; a FalkorDB on its image's defaults has it.)
- **Failures say so.**
  - Display rules that couldn't be checked left the canvas without tags, as if nothing
    matched. The rule list now says so, and why, with **Retry**; the browser also waits as long
    as the server may take (150 s), instead of giving up at 45 s and asking again.
  - A page of results after the first that failed to load only logged to the console. It now
    says why, with **Try again**, and the Studio tables stop asking by themselves.
  - Errors read the server's own reason — "the graph store node holding this graph is
    restarting or failing over" — instead of "Too many requests" or a generic message, and an
    export's failure no longer shows its raw reply.
- **Ask reads common questions the right way round.**
  - `what does orders feed`, `what does orders affect`, `impact of orders` and `what breaks if
    orders changes` ask what *orders* feeds. `where does orders come from`, `what does orders
    depend on` and `what does orders use` ask what feeds it. All of them read as "orders that
    feed something" before. The subject is looked up by name, not searched for.
  - A named relative of a lineage relationship — `datasets that feed "CFO Revenue"` — takes in
    what is inside it, as the canvas's right-click questions do (a dataset's lineage runs
    through its columns). **just it** reads the entity alone.
  - `unowned` and `owned by` use the View's own owner property. In a View without one, Ask now
    says so instead of matching everything.
  - `without a steward`, in a View with no such property, is said back. It used to read as
    "name doesn't contain steward", which is nearly everything.
  - `datasets with more than 100 columns` keeps the count.
  - Relationships nested more than 3 deep are said, not dropped.
  - The Technical example question reads the way data flows.

### Known limitations

- Ask can't tell a container from an entity with nothing inside it before it looks the name up.
  So **it and what's inside** is offered for every named lineage relative; for an entity with
  nothing inside it, both readings find the same.
- When the graph store doesn't answer, the rule list and **Load more** say so in the server's
  words — "…is not answering; retrying automatically" — but they ask again only when **Retry**
  or **Try again** is pressed. Making both ride out an outage on their own is the next change.

---

## [Unreleased] — "Inside" anywhere in a query, searches that start from a thing's ancestors, and layer names with spaces

### Added

- **"Inside a container" anywhere in a query.** Under an **OR** or a **NOT** group, or as a
  relationship's condition, **Inside a container named…** (`inside @"…"` in Code mode) tests each
  entity: the container itself, or anything up to 12 levels below it (fewer in a shallower View).
  At the top of a query it still limits the whole search. So a thing's *family* — it, everything
  inside it and every container above it — is one query: `inside @"X" OR descendant(@"X")`. It
  works at either end of a Connections search, and in display rules. Inside a relationship's
  condition, the Form's palette now offers **Inside a container named…**, **Inside Subtree** and
  **Root in view is…**.
- **Layer names with spaces in Code mode.** `layer:Reporting layer` and `layer = Reporting layer`
  read as one name when the View has a layer called that, ignoring case and spacing; the
  longest name the words spell wins, and the words after it are the rest of the query. Quoted,
  `layer:"Reporting layer"` always reads whole. Suggestions offer the View's layers while a name
  of several words is typed, with or without a quote, and write the picked name in quotes,
  closing an open quote once. A type, tag or property name that needs quotes is written in them
  when picked, as the first value after `type:`, `tag:`, `layer:` or `has:`.

### Changed

- **A search starts from the things it names.** A condition in the query's top-level AND that
  names entities — `@"X"`, its parent (`child(@"X")`), its ancestors (`descendant(@"X")`), or an
  OR of those with `inside @"X"` — is now where the search starts: those entities are found from
  *X*, up or down the hierarchy, and only they are tested by the rest of the query. A
  Connections end that names its entities this way is the end it starts from. On 2 million
  entities and 6.85 million edges, against the previous version on the same machine, with every
  count exact: the 100,000 connections out of a column's containers in 1.6 s rather than 15 s;
  those from one container's family to another's in 0.55 s rather than 28 s; and those from a
  layer into a container's family in 1 s rather than 110 s.
- **An ANY query holding an "inside" row runs as written.** Before, the panel lifted an **Inside
  a container named…** row out of an **ANY** (OR) query and used it to limit the whole search,
  because the server couldn't read it there. It is now one of the alternatives, as the builder
  shows it, and the **inside *X*** chip is shown only when it limits the whole search.
- **Code mode writes a value with a quote in it in the other kind of quote** — `owner = 'say "hi"'`,
  `tag:"O'Brien"` — and a value holding both kinds as JSON. Each reads back as it was.

### Known limitations

- **With both ends named, a Connections search starts from From.** A From whose things have
  very many edges then costs more than starting from To would: 1.9 s rather than 0.5 s, measured
  from a column's containers, one of them a dataset with 100,000 edges, into a container.
- **Unquoted layer names need the View's layers.** Code mode reads `layer:Reporting layer` as
  one name only where it knows the View's layers. The filter palette's typed-in query, which
  doesn't, reads it as `layer:Reporting` and a name search for `layer`: quote the name there.

---

## [Unreleased] — Connections in the search panel, on the canvas, in Code mode and Ask

### Added

**Find: Entities · Connections.** The Advanced Search query card can find the edges themselves.
Switch **Find** to **Connections** and the query becomes **From** → **Through** → **To**:
- **From** and **To** are each an ordinary query, with its live count.
- **Through** picks the edges: any link, lineage, containment, any edge or chosen edge types. It
  sets the direction (From → To, or either way) and takes an edge filter.

The results list every edge: source → type → target, each end with its parent, and type chips
counted exactly. A row shows both ends on the canvas, opens either end, or copies the edge's id.
The match bar counts connections, and `J` / `K` step through them. When nothing matches, the
panel says how many entities meet each end and offers the fixes that fit. Connections also work in:
- **Search Studio**, as a table;
- **Export**, with fixed edge columns;
- the **Library**, with a **Connections** badge;
- the **Sentence** view, which reads them as "Connections from … to …".

**Connections on the canvas.**
- **Both ends light up**, with their containers, and so do the lines that draw the matched edges.
  Each line has a badge saying how many matches it draws (**N+** while more pages remain), and the
  other lines dim.
- **Matches folded inside collapsed containers** light the line between the containers on screen,
  even where no summary of their connections was built. Opening a container moves the light down
  to the exact edges.
- **On Hover and Adaptive** draw the lit lines too, up to 1,000, with a chip for the rest.
- **Hidden kinds of flow:** a match of a kind hidden in the **Flows** panel stays hidden, and the
  match bar offers **Show them**.
- **The Graph canvas** lights its matched lines as well, alongside your own highlights.

**Code mode.**
- `from(type:dataJob) to[PRODUCES](type:dataset)` is a Connections search. `linkedTo(…)` makes it
  either way, `.via(…)` adds an edge filter, and `from() to(layer:Gold)` starts from any entity.
- Suggestions offer the edge types inside `to[` and where the edges go after `from(…)`.
- **Suggestions cover everything Code mode reads.** After a property's name, every operator in
  the Form's words (`IN (…)` *is one of*, `BETWEEN … AND …`, `WITHIN LAST …`, `IS SET`…); inside
  `IN (`, the property's values, leaving out those listed; durations after `WITHIN LAST`; the
  endings a comparison takes, where they change it; and the words that were missing:
  `hasUpstream`, `hasDownstream`, `hasIncoming`, `hasOutgoing`, `qname:`, `description:`,
  `ancestor*2(…)` and `.via(…)`. A test fails if an operator or a keyword the parser reads isn't
  offered.
- `⌘I` selects an end, then the whole connection.
- **Examples** gain three Connections lines.

**Ask** reads "connections from columns tagged PII to dashboards through produces, either way".
Each end is read as a question of its own.

**A guide page for everyone.** [Finding Connections](/guide/finding-connections) explains what a
connection is and walks through a first search step by step, with pictures. It gives worked
examples in the Form, Ask and Code, explains what the canvas shows, and says what to do when
nothing matches. It covers everything coming into one thing, the hierarchy at either end (a
parent, a grandparent, what a thing holds and how many), and how the canvas rolls the actual
connections up between closed containers. The glossary gains *Connection*, *Edge type*,
*Either way*, *From / To* and *Through*, and the guide's home page gains a card and a question
for it.

### Changed

- **"Connection" means the edges search now.** Code mode's errors call a relationship a
  relationship: "A relationship follows [lineage], [links] or edge types…", and ".via(…) follows
  feeds, fedBy, linkedTo or a connection's to(…)".

### Fixed

- **Load more past an entity search's first page.** The next page dropped the facets the first
  page asked for, so the server refused its cursor as issued for a different query.
- **The canvas search box** counted a Connections answer as "8 matches · 0 layers". It now says
  "8 connections".

### Known limitations

- **Connections are direct edges only.** Multi-hop connections are future scope: the edges of
  every route of up to N hops between a From and a To match.
- **The canvas lights the first 2,000 matched edges loaded.** The list, counts and export cover
  every match.
- **On a Graph view, the search panel squeezes the canvas to nothing.** This is an existing layout
  fault, and closing the panel ends the search, so no search's highlight shows there yet.
  Context Views show it in full.
- **Unlit lines don't dim on the Graph canvas.** That holds for a search and for a click
  highlight: its lineage lines ignore the opacity they're given. The lit lines still stand out.

---

## [Unreleased] — Connections: edges as search results (API)

### Added

**Connections: a search that returns edges.** A new predicate, `edges`, asks for edges instead of
entities: every direct edge whose source meets one condition (`sourceWhere`, "From") and whose
target meets another (`targetWhere`, "To"). It can go through named edge types or a class, and
each edge can meet an edge filter. Edges are taken as stored, or `either` way, each edge once.
"Every edge from a string column called bob to anything whose parent's family is smith" is one
query. So is "from a table or any of its columns into the Sales layer". Each end takes any entity
condition: properties, types, tags, names, "inside a container", layers, and relationships such as
"its parent is…".
- **Every match, counted exactly.** It runs on the uncapped engine and pages through every match
  in a fixed order (source name, target name, type), with exact totals per edge type.
- **What each edge carries:** its id, type and properties, and both ends, each with its parent and
  containers.
- **The other search endpoints:**
  - **Counts** take a Connections search as an item.
  - **Exports** write each edge with its ends and their parents.
  - **Explain** shows the whole search as one statement, ready to edit and run in the Cypher tab.
- **Scale:** on 2 million entities and 6.85 million edges, a selective search answers in about a
  second, and one matching 127,000 edges finishes in 13 s, exactly.

See [the developer reference](docs/features/search-and-rules-reference.md#connections-edges-as-results).
The search panel, highlighting on the canvas, Code mode and Ask are in the block above.

### Known limitations

- **Connections are direct edges only.** Multi-hop connections are future scope: the edges of every
  route of up to N hops between a From and a To match, with conditions on the entities between.
  Until then, a path pattern lists routes, and a relationship tests reach.
- **Both ends read native property values only**: a value kept as raw JSON doesn't match at either
  end, as in a relationship's condition.
- **A Connections search needs the uncapped engine.** It isn't a display rule, can't be used through
  a share link, and has no facets or sort.

---

## [Unreleased] — Search at any width, saved searches across Views, and Code mode that edits like an editor

### Added

**Saved searches from other Views.** The Advanced Search **Library** has an **Other views** tab: your
own named searches from other Views, then the searches saved on the workspace's other Views that you
can open — those over the same data source first. Click one to run it here; people who can edit the
View can **Copy** it in. In the API, `GET /api/v1/views/{view_id}/library/from-other-views`.

**A search as a file.** **Download** on any saved search writes `<name>.library.json`, a library
file holding just that search. **Open file…** runs one in any View — or a search's own JSON, or a
single condition; a file of several opens in **Import library…**.

**A display rule from any saved search.** **Make a display rule** on a saved search, in any tab of the
Library, opens the rule editor on it, named after it, without loading it first.

**Select as in a code editor.** Code mode shows its selection, in light and dark. Double-click selects
a word — and, on the word a condition starts with (`tag`, `outgoing`, `NOT`, a property's name), the
whole condition. `⌘I` / `Ctrl+I` selects the condition around the cursor, then its group, then the
whole query. Dragging, copy, paste and undo work as anywhere.

**Generic ontologies, worked through.** A data source that models only *Category* **has** *Entity*
**has** *Entity*, as deep as it goes, with one lineage edge between anything (`LINEAGE`, `FLOWS_TO`),
takes every relationship: every leaf (`no child()`), exactly five levels down (`ancestor*5(…)`),
leaves with a direct `LINEAGE` edge into another layer. A new live test asks these of FalkorDB on
every engine and checks them against the reference semantics; the guide has the examples.

### Changed

- **The header's actions fold their words away** — least-used first, keeping their icons, tooltips and
  accessible names — when the row can't hold them beside the search box, and move to a line of their
  own under it when even that doesn't fit. They used to run past the canvas, out of reach.
- **The Advanced Search panel leaves the canvas at least 480 px.** Its edge follows the pointer without
  lag, and the width you let go at is the one remembered.
- **Menus close when what opened them scrolls out of sight**, instead of floating over the panel's
  header, and **Add filter** opens upward when there's more room above.
- **Search Studio's results and the query card fit narrow widths**: columns shrink before they
  overlap, and the card's title row wraps.
- **Loading a saved search runs it**, from any tab. It used to fill the card only, with nothing on
  screen to run it when the builder was folded away.
- Code mode writes an exact depth as `ancestor*5(…)`, not `ancestor*5..5(…)`.

### Fixed

- An edge type named `LINEAGE`, `LINKS`, `ANY` or `CONTAINMENT` couldn't be named in Code mode: the
  word was read as the class. Quote it — `outgoing["LINEAGE"](…)` — as completion and the printer now
  do.
- A list in a filter's editor — the types, tags or values to pick — opened in the window's top-left
  corner, over the app's header, and after a scroll stayed where the editor had been. It opens on its
  field now, below it while five rows fit there (not over the editor's own controls), and follows it.
- Code mode's selection was invisible: its colour wasn't a valid CSS value.
- The Property Manager's coachmark showed through Search Studio.
- The **Group as AND / OR** bar sat off-centre.

### Known limitations

- "Feeds a layer other than its own" names the layer; for every layer at once, join one such
  condition per layer with OR.
- **Other views** lists at most 500 saved searches. Your own named searches there are the ones kept in
  this browser. API keys can't list them: a script reads each View's `GET /library`.

---

## [Unreleased] — Search in Views with layers and hand placements

### Fixed

- A View crashed ("This view encountered an error") as soon as search results arrived if one of its
  layers had been saved without its entity types, as a View written through the API can be. Such a
  layer now claims no type, and the rest place as before.
- In a View set to hold every entity of its types, search looked only inside the entities placed by
  hand, and with *One placement rule for every view surface* off the panel filed every other match
  under **Not on this canvas**. Hand placements now bound search only in a curated View: one set to
  hold every entity searches all of them, and places a match by its type.

---

## [Unreleased] — Connections: any edge, either way, and layers as the View places them

### Added

**Connections through any edge.** A relationship follows lineage, **any link** — every edge type but
the hierarchy's, so tags, glossary terms and jobs too — or the **edge types** you name, in whatever
case you type them: "jobs that write a PII dataset", "datasets linked to anything in Finance",
"glossary terms nothing is defined by". An edge type the data source doesn't have is refused,
naming the nearest it does ("did you mean PRODUCES?"). Edge counts and graph shapes take the same
choice: **No links at all**, **No edges at all**, **Number of edges…**. In the API,
`edgeClass: "links"`, and `edgeClass` on a relationship.

**The connection card.** In the Form a relationship reads as a sentence — **Feeds** · **at least
one** · *dashboard* — with verbs that describe the entity you're finding: *Is directly inside*, *Is
inside*, *Sits under*, *Directly contains*, *Contains*, *Feeds*, *Is fed by*, *Is linked to*. **More
options** holds the steps, which edges (*Lineage*, *Any link*, *Edge types* picked from the data
source's own, each with the entity types it joins), the direction and the conditions every edge
walked must meet. Edge counts have a Form row. The palette adds *Contains, at any depth*, *Is linked
to*, *Connected through an edge type* and *Something inside it feeds*, and the canvas menu **What’s
linked to this**.

**Finished filters read as one line.** In the Form, a complete filter folds to its words — *Type is
Dataset*, *Is tagged #Certified* — and each part you picked opens its editor where it is; **Show
all options** opens the full card. A new or unfinished filter opens as its card and folds once it is
complete and you move on. Relationships, paths and edge counts keep their cards.

**Connections in Code mode.** `feeds(…)`, `fedBy(…)`, `linkedTo(…)`, `outgoing[PRODUCES](…)`,
`incoming(…)`; `noIncoming`, `noLinks`, `noEdges`, `noIncoming[DEFINED_BY]`;
`edges[PRODUCES](in) >= 2`. Completion offers the data source's edge types inside `[…]`, and an
edge type it doesn't know is underlined as you type.

**Compare two properties of the same entity.** "Datasets past their freshness SLA":
`freshnessHours > {slaHours}` in Code mode, **Compare with → Another property** in the Form,
`valueKey` in the API. An order compares as numbers and equality as text, unless you say otherwise.

**Layers the way the View places them.** **In layer…** finds what the View places in a layer by the
shared placement rule — by hand, by the layer's rules, or with its container — not only what was
created or moved there. The picker lists the View's layers by name; Code mode reads
`layer:"Reporting layer"`; it works as a relationship's far end too.

**Follow lineage far, to any far end.** A relationship at the top of the query asking for at least
one relative went up to 10 hops only to entities it names. Now one a query goes as far to a far end
that is a condition: it is traced from everything that condition matches across the data source.
"Dashboards fed, within six hops, by an uncertified dataset."

### Changed

- In Code mode, `feeds`, `fedBy`, `linkedTo`, `outgoing` and `incoming` start a relationship when
  `(` follows (after any `[edge types]` or `*steps`), and `noIncoming`, `noOutgoing`, `noLinks`,
  `noEdges`, `hasIncoming`, `hasOutgoing` and `edges(…)` are graph shapes and edge counts: they used
  to be searched for by name. Quote one to search for it. Code mode prints relationships in the new
  words; `upstream(`, `downstream(` and `neighbor(` read the same as before.
- **Add filter → Relationships** reads as verbs: *Parent is…* is now *Is directly inside…*, *Any
  container above it…* *Is inside…*, *Contains…* *Directly contains…*, and *Fed by…* *Is fed by…*.
  **Number of edges…** moved from **Advanced** to **Graph shape**.
- **Feeds…** and **Is fed by…** start at up to 3 steps, as the canvas's questions and Ask do; they
  started at one.

### Upgrading

- `edgeClass: "any"` on an edge count or graph shape now counts every edge type the data source has,
  not only lineage and containment: an entity whose only edges are a tag or a glossary term no
  longer counts as having none.
- A named edge type the data source doesn't have is now a 400 that names the nearest one, where it
  used to match nothing; a containment type named on a connection is a 400 too.
- The layer filter now finds what the View places in the layer, not only the `layerAssignment`
  stamp: a saved search or display rule with a layer filter can match more. A value no layer of the
  View has keeps matching the stamp, and says so. With *One placement rule for every view surface*
  off, a few entities can sit in another column on the canvas than the one search finds them in
  (`docs/services/ASSIGNMENTS.md`).

### Known limitations

- A layer filter follows a View that places at most 1,000 entities by hand, and as many layer rules
  as FalkorDB parses quickly (some thirty that compare properties); past that it is refused in plain
  words. In a containment cycle it follows edges the canvas ignores.
- Ask doesn't read edge types or links yet ("produced by", "linked to"), and the Sentence view hands
  edge counts to Code mode.
- **No**, **only** or a count past 3 hops, or more than one relationship traced past 3, are for
  Cypher (**Cypher tab → Edit and run**).

---

## [Unreleased] — Ask the graph: plain words, Search Studio, relationships, names, routes and your own Cypher

### Added

**Ask in plain words.** Beside its filters, the query card takes a question in plain words: "datasets
that feed finance dashboards", "unowned datasets", "datasets in Snowflake updated in the last 7 days". Before anything
changes it reads the question back — what it reads as, and how many that finds — offers the other
readings of a word that has several, lets you pick among entities sharing a name, and says which
words it searched for by name. It is rule-based, reading the View's own types, tags, properties and
layers: nothing is sent to an AI service. **Enter** runs it; starting with "and" adds to the query.

**A query as a sentence, with its map.** The new **Sentence** mode reads the query the way you'd say
it — *Find* **datasets** *that* **feed** **a dashboard** — every word a token you click to change,
with a map of the query's shape whenever it has a relationship or a route. The card still opens on
**Form**, the filter cards, for everyone; Sentence is the guided alternative, a click away.

**Counts as you build.** Each Sentence line says how many still match once it is added, and the map,
the Ask preview, recipes and type chips carry counts too — all before anything runs. On a very large
View, **Options → Live counts** turns them off. `POST /search/counts` takes `purpose: "search"` to
count a search's conditions, lineage of more than one hop included; rules keep their one-hop limit.

**When nothing matches.** The Sentence line where the matches run out is marked before anything
runs, with up to three fixes, each counted, one click to apply. An empty answer leads with the same,
whichever builder you use.

**Refine from the answer.** Chips over the results narrow the query to one type, or leave one out,
each counted; a match's breadcrumb narrows to inside a container; a match says why it matched. Rows
take their icons and colours from the ontology.

**Search Studio.** The panel opens out over the canvas (**Open Search Studio**, `E`, or the command
palette): the query; the matches as a table, whose picked rows can be framed on the canvas, kept as
the only ones, left out or copied; and the View's types, tags and properties, counted exactly, a
click adding one to the query.

**Recipes.** Ready-made questions by intent — impact, root cause, governance and PII, documentation
gaps, ownership, cleanup, discovery — in the View's own words, each counted, and offered only when
the View holds what they name: on the empty query card, in **Library → Recipes** and in an idle
Studio. One with something to fill in opens at it.

**Guidance.** A first-run tip points at Search Studio, and the guide is a click away. The command
palette gains **Ask about this view** and **Open Search Studio**. The panel's edge resizes from the
keyboard, and the Sentence builder tells screen readers its settled total, or where the matches run
out.

**Search by relationships.** Advanced Search finds entities by the entities related to them: up
the containment tree (a parent, any ancestor, the top-level container), down it (children, any
descendant), or along lineage (what feeds it, what it feeds, either way). "Datasets whose parent is
a domain", "tables with a PII column", "tables where every column is described", "more than 100
columns", "feeds a dashboard within three hops whose parent is *Finance*". A relationship's
condition is any filter — other relationships included, three deep — and a lineage relationship
can require every edge it walks to meet a filter. **Add filter → Relationships** in the panel and in
the rule editor; `parent(…)`, `every child(…)`, `count(child(…)) > 100` and
`downstream*..3(…).via(…)` in Code mode; `"kind": "related"` in the API. Every match is found and
counted exactly, and display rules, counts and exports take relationships too.

**Name entities instead of pasting URNs.** Every filter that names entities — inside a container,
within N hops, the ends of a path, and the new **Is a named entity** — takes a path of display names
from the top: `Country / United Kingdom`, `Country / ** / London`, `** / orders`. The picker says
as you type how many entities a path names, and where they sit. A name means the same in every
environment, so saved searches, rules and library packs that use names keep working after they
move. `POST /search/resolve` answers what a path names; every search reports it in
`scopeDiagnostics.resolvedRefs`.

**Routes between conditions.** Either end of a path can be a condition: "every route from a topic
to a dataset through edges in stream mode". Paths have a visual editor now (**Add filter →
Advanced → Paths from A to B**).

**The properties you put on edges.** Edge filters — on paths, within N hops and relationships —
read the properties users add to edges, not only the platform's own fields: is set, is not set,
is, is not, is one of, is none of. Discovery says where each edge key is kept
(`edges[].storedAs`).

**Questions from the canvas.** Right-click an entity for **Everything inside this**, **Its
children**, **What feeds this**, **What this feeds** or **Routes from this to…**; with several
selected, **What all N feed** and **What feeds all N**. On a container, the lineage questions take in
everything inside it — a dataset's lineage often runs through its columns — and the server walks out
from the container's contents once, so the answer costs what the container's own lineage costs, not
what the graph does. A match found through lineage offers **How it matches**: its routes to the
relatives it was matched by.

**A query editor that knows the language.** Code mode is a real editor now: words are coloured by
how they are read, a red underline marks where a query stops making sense and says why, and
suggestions offer what fits where the cursor is — entity types, tags, a property's values, edge
properties inside `.via(`, entities by name after `@"` — from the View's own data. **Reads as**
says the query in words while you type, and **Examples** insert a ready-made condition. `Esc` undoes
your edit, and a query that doesn't read is never applied.

**The Cypher tab.** The query card's third mode shows the query in words and the Cypher a search
runs as — built by the same code that builds the run, so it is exactly what is sent — with its
parameters and notes. **Copy with values** gives a statement that runs as it is anywhere Cypher
runs (`inlinedCypher` on `POST /search/explain`).

**Your own read-only Cypher.** On FalkorDB and Neo4j data sources, **Edit and run** on the Cypher tab
runs your own Cypher on the whole data source, starting from the search's own statement. Answers
come back as a table of typed values — nodes, edges and paths as chips that open to their
properties — and **Highlight on canvas** lights up the entities an answer names. It is for everyone
whose role reads the workspace's data sources (the new `workspace:native-query:read` permission,
which an administrator can remove from any role), and for someone a View is shared with directly
when the share turns on **Query data**. Writes, `LOAD CSV`, other databases, plugins and parameters
are refused before the query runs; rows, time and size are capped; every run is recorded in the
activity log. The **Native read-only queries** switch turns it off. `POST /search/native`.

**Examples.** Four example queries in `docs/examples/search-and-rules/queries/`, and a **Holds PII**
rule in the governance pack.

### Changed

- In Code mode, `parent(`, `child(`, `ancestor(`, `descendant(`, `root(`, `upstream(`,
  `downstream(`, `neighbor(` and `count(` start a relationship, and `@"…"` names an entity — only
  when `(` or the quote follows directly: `root cause` and `parent (x)` are still a search for the
  words.
- A path in a saved search opens in the visual editor instead of as JSON.
- New settings: `DEEP_SEARCH_MAX_RELATION_DEPTH` (3) and `DEEP_SEARCH_RELATION_MAX_HOPS` (3).
- An empty query card lists every filter under the search field; the **All filters** link, which
  opened the drawer's options instead, is gone.
- The query card reopens on the mode you used last — Form, Sentence, Code or Cypher — and opens in
  Form until you choose another.
- **Library → Templates** is now **Recipes**, and recipes replace the empty card's example cards.
- Over an answer that stopped short, Business reads what it means in plain words, with the engine's
  account behind **Why?**. The Cypher tab folds its cap, parameters and notes under **Engine
  details**, open for Technical.
- Type chips over the results change the query; they used to filter only the rows already loaded.
- **Enter** on a button in the search panel presses it; it used to reveal the current match.
- Relationship sentences say the edges a relationship walks after its condition: "has a target that
  has an ancestor that is Tableau, through edges where logic is Direct Query".
- The drawer keeps Options and JSON; the compiled Cypher moved to the Cypher tab.
- The JSON editor follows the light and dark themes.
- New settings for native queries: `NATIVE_QUERY_DEFAULT_ROWS` (200), `NATIVE_QUERY_MAX_ROWS`
  (1,000), `NATIVE_QUERY_DEFAULT_TIMEOUT_MS` (10 s), `NATIVE_QUERY_MAX_TIMEOUT_MS` (30 s),
  `NATIVE_QUERY_RATE` (20 a minute per person), `NATIVE_QUERY_CONCURRENCY` (2 per data source per
  process) and `NATIVE_QUERY_MAX_REPLY_BYTES` (16 MiB).

### Fixed

- With results showing, the search panel's header pushed **Close** past the panel's edge at its usual
  width. Its chips now shrink to icons when room runs short, and take a second row at the narrowest.
- A path with an edge filter on a value (`confidence >= 0.8`) failed: the filter's parameters were
  never sent with it.
- On the capped engine (aggregate-only searches, facets), *Within N hops* was applied after the
  candidate cap, so it missed matches past the cap and counted candidates it then dropped.
- A display rule using a lineage shape (*No lineage edges*, *No upstream lineage*, …) failed in rule
  membership with a type mismatch, so its chips never showed.
- An edge filter on a property a user added to edges matched nothing.
- Edge filters had no size limit; they now nest at most three groups deep and hold at most 16
  conditions.
- A search that failed or was cancelled wiped the query; it now stays in the box.
- Search errors showed raw server text (`API Error 422: {"detail": …}`); the error card and the match
  bar now say what is wrong in plain words.
- In Code mode, clicking away from a query with an error applied an empty query and wiped the one you
  had; some errors read `[object Object]`; `rowCount >` threw instead of saying what was missing; an
  unclosed `"` or `@"` went unreported; and `tag:PII,GDPR` was read as three terms instead of either
  tag.
- The compiled Cypher the panel showed could differ from what a search ran (its candidate cap,
  `LIMIT`, scope and incomplete rows), and a late answer could replace a newer one.
- A date comparison (`updated > 2024-05-01`, *in the last 30 days*) could crash FalkorDB, and with it
  every user's queries, when it met a short text with an accented letter or an emoji (`Zoë1`):
  FalkorDB 4.18 reads past the end of such a text when a slice starts at or past its last
  character. The comparison now reads its positions from the text padded with zeros, which never
  starts past the end and decides exactly the same.
- A deeply nested search could hold FalkorDB for seconds before running at all: its parser reads a
  condition with nothing after it twice, so each level of nesting doubled the time to parse the
  statement — four times over for a NOT — and no timeout bounds that time. Five NOTs inside each
  other took over a second a statement, twenty for a count; three relationships inside each other
  with NOTs between them, as long. The compiler now writes nested conditions so the time grows with
  the size of the search, not its depth: a relationship's test of each relative carries an
  operator after it (`= true`, `+ []`), and a group nested in another that holds one is a
  one-item comprehension's `WHERE`, which FalkorDB's filter still short-circuits. Groups at the
  top of a search, and groups of plain conditions, are written as before. A statement FalkorDB
  would still take over half a second to parse is refused in plain words instead of sent.

### Security

- A share link could follow lineage out of its View: a path returned the entities on it, and a
  hop test answered yes or no about entities the link can't see. Searches, explains and exports
  that follow lineage or relationships now answer `403` for share links; in rule membership and
  counts only the rule that does is refused, so the other rules still colour the shared View.
- A share link's name references are resolved inside its View only.
- Native queries are read-only three ways: the engine's read-only mode (`GRAPH.RO_QUERY`, a Neo4j
  `READ` transaction that is always rolled back), Neo4j's own plan check before anything runs, and
  a guard in front of both that reads the query as tokens. They are never open to API keys, to a
  View's visibility or to drafts, and a run's activity record is committed before any row is
  returned — no record, no rows. See
  [Native read-only queries: security](docs/NATIVE_QUERIES.md).
- On FalkorDB, a native query may start `substring()` only at 0: started anywhere else it can crash
  the server on accented text, so one person's query could stop everyone's. `left()` and `right()`
  do the same job safely, and the refusal says how.
- On FalkorDB, a native query nested so deeply that FalkorDB would take over half a second just to
  parse it is refused: twelve `NOT (` inside each other took it over a minute, a thread no one else
  could use meanwhile. The refusal says how to write the same query to parse at once.

### Upgrading

- **Run the upgrade job.** Migration `20261024_1000_native_query` adds the
  `workspace:native-query:read` permission, grants it to every built-in and custom role that holds
  `workspace:datasource:read`, and adds `resource_grants.can_query_source` (the share's **Query
  data**). Downgrading removes them.
- **Native read-only queries is on by default.** Turn it off under **Administration → Features**
  before people can run their own queries, or remove the permission from roles that shouldn't have
  it.
- Set FalkorDB's `TIMEOUT_MAX` and `QUERY_MEM_CAPACITY` (and Neo4j's `db.transaction.timeout` and
  `db.memory.transaction.max`), and limit the database hosts' outbound network: both engines run
  `LOAD CSV` as a read, so the guard is what stops it. See
  [Operator hardening](docs/NATIVE_QUERIES.md#operator-hardening).
- The relationship settings default to what the panel offers.

### Known limitations

- A relationship follows lineage at most 3 hops, except one at the top of the query asking for at
  least one relative: it goes up to 10, walked from the entities it names, or — one a query —
  traced from at most 200,000 entities its far end matches. Complete end-to-end lineage stays the
  Trace feature's job.
- An edge property users added takes presence and equality only, and a key of a nested object
  reads as present when it is only nested.
- A relationship's condition tests a relative's native properties; a value kept as raw JSON
  (`propertiesRaw`) doesn't match there.
- The first run of a new relationship shape can take up to about half a second longer while
  FalkorDB plans it (a number comparison in a relationship's edge filter); later runs reuse the
  plan.
- **How it matches** draws routes up to 4 hops, and routes a path lists stop at 128.
- Share links can't use relationships, paths or *Within N hops*.
- Counts as you build need a FalkorDB data source; on other engines, and through a share link, the
  numbers don't appear until the query runs.
- Ask reads the phrasings its rules know; other words are searched for by name, and it says which.
- The Sentence view hands *Within N hops* and *Number of edges* to Code mode, and Form's **Group as**
  for several selected rows stays in Form.
- A native query reads the whole data source, not only the View, including internal bookkeeping
  such as rollup edges. A share's **Query data** stays on until someone turns it off, even if the
  person who turned it on later loses their own access.
- FalkorDB may keep working on a native query past the client's deadline, until its own
  `TIMEOUT_MAX` stops it; Neo4j can't cap one huge row on the client, so its transaction memory
  limit is what bounds it.
- Native queries use the data source's existing login; the engines' read-only modes keep them
  read-only, not the login's privileges.

---

## [Unreleased] — Service accounts: self-service, from workspace access to reading every workspace

### Added

- **A workspace lets a service account in as it lets a person in.** Its admins and stewards add
  one on **Members** — **Add member**, then **Service account** — which says what each account is
  for and who manages it, and give it what they could give a person, among the roles a service
  account may hold, for a while if they like.
- **Its managers ask a workspace for access** from the account's page, choosing a workspace, a
  role and why; the workspace answers as it answers a person, seeing what the account is for, who
  manages it and who asked. A role given for a while can be asked to be kept, and a request
  waiting on a workspace is listed on the page, where any of its managers can withdraw it. The
  activity log names who asked.
- Nobody answers a request for a service account they manage, or one they asked for. A request
  for one is never answered with a team or pointed to the identity provider, and where the
  provider decides who is in a workspace, only its admins give a service account access — not as
  an exception, which would end within 90 days.
- **The admins and stewards of a workspace it is in can open its page**, to see what it is for and
  who manages it, with its roles in the workspaces they can open.
- An administrator giving it a role through the API (`POST …/service-accounts/{id}/roles`) can end
  it on a date (`expiresAt`).
- **Removing someone shows the service accounts they could still act through.** When a workspace
  admin removes someone who manages a service account — themselves or through a team — whose role
  there gives more than they would keep, the preview names it, and offers to remove that role too.
- **A service account can be deleted**, by its managers or an administrator, once nothing runs as
  it: its keys stop at once and its requests still waiting are withdrawn. For 30 days it can be
  restored as it was — its keys, roles and managers — from its page, where its managers still find
  it; then the hourly pass purges it, revoking its keys and removing its roles and managers. Its
  name stays in the activity log. An administrator's delete holds it, so only an administrator
  restores it.
- **Administration → Service accounts** narrows to the accounts that need a manager or that an
  administrator holds, to those a person or a team manages, and to those with a role in a
  workspace; **Deleted** lists those that can still be restored.
- Someone removed as a service account's manager is told, unless they still manage it through a
  team.
- **Who else may create a service account is a policy** the administrators of service accounts
  set under **Administration → Service accounts**: only them, as it ships; anyone who lets people
  into a workspace; or anyone — each up to a number of live accounts (10 unless set), and, if they
  choose, only with a team they're in managing it. Where it lets them, people create one under
  **Account → API keys → Service accounts you manage**, managed by them or a team they're in; it
  reaches nothing until a workspace gives it a role. Changing the policy is recorded in the
  activity log. See ADR-029.
- **A service account can read every workspace**, for an integration that reads across the whole
  organization: an org admin or a super admin chooses **Let it read every workspace…** on its
  page. Its keys then read every workspace's views, data sources, semantic layers, catalog and
  providers — those created later too — as far as each key reaches, and change nothing. Its
  managers can take that away. It is the new platform role **Org reader** (`org_reader`), which
  carries `system:org-viewer` alone; of any platform role, a service account keeps only that.
  Appointing a manager counts it, as it counts the account's roles. See ADR-030.

### Changed

- Adding a service account on a workspace's **Members** tab used to answer `409`; it is added
  there now, under the rules above.
- The hourly check of who manages each service account locks only the accounts whose standing it
  changes, a batch at a time, and skips any a request is changing, rather than locking every
  account for the whole check.

### Upgrading

- The upgrade job adds nullable columns, and nothing else is to run:
  - `access_requests.requested_by` (`20261025_1400_sa_requests`): who asked for a request made for
    a service account;
  - `service_accounts.purged_at` (`20261025_1600_sa_purge`): when a deleted one was purged;
  - `platform_settings.sa_who_may_create`, `sa_per_person_limit` and `sa_require_team_manager`
    (`20261026_1000_sa_policy`): who may create a service account. Unset, only the administrators
    of service accounts may, as before.
- It also seeds the **Org reader** role (`20261026_1200_sa_org_read`), with its one grant,
  `system:org-viewer`. Nobody holds it until an administrator gives it to a service account.

---

## [Unreleased] — Service accounts: their managers run them

### Added

- **Each service account has its own page**, for its managers and for the administrators of
  service accounts alike: how it stands, who manages it, where it has a role, and its keys. It
  replaces the account's keys page under **Account → API keys** and its dialog under
  **Administration → Service accounts**, and links to either open it. Reading an account now says
  what you may do with it (`can`).
- **Its managers run it.** Besides making its keys, they rename and describe it, disable and enable
  it, appoint and remove managers — never the last one — and take away roles it no longer needs.
  Giving it a role is still an administrator's to do.

### Changed

- **Appointing a manager may give them only what they hold already, or what you could grant
  them.** For each of the account's roles, the new manager must hold every permission it gives the
  account there — a team, through its own roles — or you must be able to grant it there. Before,
  you had to be able to grant every one of its roles yourself. The same rule now decides who may
  add someone to a team that manages a service account, which used to take
  `system:service-accounts:manage`.
- **An administrator's disable holds an account.** Disabled by someone holding
  `system:service-accounts:manage`, an account stays disabled until one of them enables it; its
  managers can't.
- Notices about a service account link to its page.

### Upgrading

- The upgrade job adds `service_accounts.admin_hold` (`20261025_1200_sa_admin_hold`) and holds
  every account disabled today, since an administrator disabled each of them. Nothing else to run.

---

## [Unreleased] — Fixes for integrations

### Fixed

- **An import or export sent again with its `idempotencyKey` answers with the job it started.** A
  key already used on the graph answered `503` and left an empty "Import" draft behind. A key is
  now its sender's own: sent again, it answers `202` with that job, starting it if its file never
  arrived, and a key that started the other kind of job answers `409 idempotency_key_reused`.
- **A graph's branch list pages correctly for someone who doesn't manage it.** Drafts they couldn't
  see were dropped after the page was cut, so a page could come back short, or empty, before the
  end. Drafts shared with a team they are in are now listed and readable, and a draft whose sharing
  is turned off is neither, to anyone not reviewing a pull request raised from it.
- **A data source's refresh can wait for its rebuild.** `"wait": "complete"` waits up to 60
  seconds, but the request was cut off after 30 and answered `504`. A refresh now has 90 seconds
  (`HTTP_TIMEOUT_AGGREGATION_SECS`).
- **A browser app on another origin can read `X-Total-Count`, `X-Request-ID` and
  `X-API-Key-Expires-At`.**
- **The view library publish script says why a key stopped.** A paused service account key waits
  for its account to have a manager again, not for a sign-in, and a key refused for the caller's
  address says so.

### Upgrading

- An `idempotencyKey` sent before the upgrade isn't recognised after it: sent again, it starts a
  new job.

---

## [Unreleased] — Service accounts: integrations that outlive the person who set them up

### Added

**Service accounts.** An account nobody signs in as, for an integration to run as. Super and org
admins create one under **Administration → Service accounts**, name its managers — people, or
teams — and give it workspace roles: any that neither administers a workspace nor lets people in.
Its managers make, rotate and revoke its keys from **Account → API keys → Service accounts you
manage**, confirming it's them as for their own keys. A key (`nxsat_…`) acts as the account,
reaches what the account's roles give it, and counts against the account's own limit of 25. An
integration swaps its `nxpat_…` key for one and changes nothing else.

**What happens when a manager leaves.**
- **Teams as managers.** A team, ideally one your identity provider keeps, keeps an account
  managed as people join and leave. Anyone in it can make keys that act as the account, which
  the page says where you choose one — so only an administrator of service accounts adds
  someone to a team that manages one, and its managers are told when someone joins.
- **Hand-over.** Suspending someone on **Administration → Users** lists every service account
  their leaving touches — those they manage themselves or through a team, and those they made a
  key for that still works — flags those nobody else manages and the keys they made, hands their
  own seats to a successor, and offers to revoke the keys they made, before suspending them.
  **Administration → Service accounts → Hand over…** hands over on its own. Whenever someone who
  made keys that still work stops answering for an account, those who still answer are told.
- **A safety net.** When an account's last manager in good standing goes — suspended, removed,
  out of their team, or no longer signing in — every super and org admin is told at once. Its
  keys keep working for a grace period (**Keep a service account's keys working after its last
  manager goes**: at once, 7, 14 or 30 days; 14 by default), the admins are reminded three days
  before it ends — again if the grace period is lengthened, and once that the keys have paused if
  it is shortened past the day — and then the keys pause (`401 api_key_unmanaged`) until a
  manager is appointed. More than five accounts at once make one notice, not one each.
- **A single-manager marker** on every account one person is all it depends on.

A new permission, `system:service-accounts:manage`, granted to super and org admins. Someone
who may manage users (a super admin) can make an account's keys without managing it; its
managers are told when they do. `POST /admin/users/{id}/api-keys/revoke-made` (with
`system:users:manage`) revokes the service account keys a person made.

A new counter, `api_key_housekeeping_steps_total{step,outcome}`, says whether each step of the
hourly API key pass completed; [Observability](/docs/observability) has an alert for the service
account check not completing.

### Changed

- A key's notices — misuse, expiry reminders, an administrator revoking it, a key revoking
  itself — go to those who answer for a service account's key: its own managers and whoever made
  the key while they still can act for it; failing those, up to 25 members of its managing teams,
  the most recently active first; or its administrators while nobody can act for it. So does
  anything said to the account itself — a workspace removing its access or setting an end date
  on it, that access about to end, a decision on a publication it asked for, an administrator
  disabling or enabling it — naming the account.
- The API explorer's API key scheme names both kinds of key, `nxpat_…` and `nxsat_…`.
- People lists, pickers, the directory, the admin user search, people counts, analytics and
  inboxes leave service accounts out; the routes about a person answer `404` for one. Where
  access is listed — a workspace's members, everyone with access, access reviews, the activity
  log — one is marked as a service account and links to its page.

### Security

- A service account never signs in: every sign-in path refuses it, an identity provider can't
  link to one, and it can't join a team or a workspace's members directly. It holds only the
  workspace roles given it on its own page: never a platform role, a team's roles, or a role
  that administers a workspace — not even one widened to after it was given — and no view,
  template or draft can be shared with it. A view it made is its own only while it holds a role
  in that view's workspace.
- A service account neither reviews nor approves a pull request, and nobody approves one opened
  through an account they manage.
- Appointing a manager, or handing an account over, takes being able to grant each of its roles:
  a manager can do whatever the account can.
- A service account key whose account record is missing is refused.

### Upgrading

- The upgrade job adds the `service_accounts` and `service_account_managers` tables and the new
  permission (`20261023_1200_service_accounts`). Nothing else to run.
- Secret scanning: widen the pattern to `nx[ps]at_[0-9A-Za-z]{38}` to find service account keys
  too.

### Known limitations

- Service accounts can't be deleted: disable one, and revoke its keys.
- Its standing is re-checked when its managers change and once an hour, so a manager who signs
  in again after their sign-in window lapsed brings its keys back within the hour. The account's
  page says what its keys do in the meantime.
- No warning before a manager's own standing lapses; the alert comes when the account has nobody
  left.
- Auditors see service accounts' keys in the API keys inventory and the activity log, but not
  the accounts' own page.

---

## [Unreleased] — Move a data source to another workspace, with its views

### Added

**Move a data source, and everything built on it.** **Move to another workspace…** on a data
source's **⋯** menu opens a guided move. Its views go with it — including those in the trash, and
those with no source of their own that read it as the workspace's default — together with their
history, its version history and its forks, open drafts and reviews, and its aggregation state
and stats. Nothing is rebuilt. The steps:

- **Destination** says, for each workspace you can see, whether you can move the source there now,
  ask its admins, or why not.
- **What moves** counts the views by visibility and shows the version history, then lists what to
  resolve first (an aggregation run, or a version-history job in progress on it or one of its
  forks, or a failed attempt to turn on version control) and what to know (the workspace's last
  source leaving, its primary source, views published to everyone, requests to publish, layout
  templates that stay behind, the forks of its version history, which move with it, open drafts
  whose owners can't reach the new workspace, a restricted source going to a workspace open to
  everyone).
- **Access** shows who keeps access, who gains it and who loses it. The new workspace's own
  members, groups and identity-provider mappings decide who reads the moved views, so the people
  and groups who read them only through the old workspace lose them — each listed with where their
  access came from (the app, a group, or your identity provider).
- **Confirm** asks why — the reason is shown in both workspaces' activity — and, when anyone loses
  access, for **I understand … lose access**.

**Nobody is left guessing.** Everyone who loses access gets an Inbox notice saying where the views
went and how to get back in, the way the new workspace takes people: **Ask to join**, **Join** when
it's open to everyone, or its admins when it's closed to requests. Both workspaces' admins are told who, the
source's panel says how many, and the move records each person and group. Nothing is copied to
keep the old audience reading: a copy would grow with people × views and would outlive an
identity provider removing someone.

**Ask the other workspace to take it.** When you administer only the workspace a source is in,
the same steps end in **Send request**. The destination's admins hear in their Inbox and find it
on **Workspaces → Requests** and as a banner on the workspace's **Data Sources** tab. Review shows
a fresh picture of what would move, who would lose access, and what has changed since you asked. They **Accept and move** — refused if anything changed after they read it — or
**Decline** with a reason you see. Requests expire after 14 days. You can cancel yours, and one is
cancelled when its source is deleted or moved some other way. One that expires unanswered is
recorded in both workspaces' activity, and you're told.

**Undo, for a week.** A completed move can be undone for 7 days — the workspace, the primary
source and the views, with the people who lost access told they have it back — while it is the
source's latest move and nothing new has been built on it in its new workspace. The source's panel says where it came from,
offers **Undo**, and lists each move under **Where it has lived**. Each moved view's activity says
where it went.

### Changed

- **`POST /api/v1/admin/workspaces/{id}/data-sources/{ds}/move` moves a source that has views**,
  which it used to refuse with a 409. For such a source it needs `workspace:admin` in both
  workspaces (a source with nothing on it still needs `workspace:datasource:manage` in both). It
  takes `previewToken` — required, with a 422 `preview_required`, when anyone would lose access —
  and returns the move's record rather than the data source.
- **A move re-files everything that named the old workspace**, including for a source with no
  views: each moved view's activity and the aggregation state now go with the versioned graph,
  which moves with its source since the release below. The graph and its forks move first, so a
  refusal from version control changes nothing.
- **Open drafts and review requests don't hold a move back**: they go with the source, its forks'
  too, and the preview names any draft whose owner can't open the new workspace. A move still
  waits while version control is busy with the source or a fork of it, or while a failed
  attempt to turn it on waits to be resumed or cancelled — which the preview now says up front.
- **Both workspaces' activity records a move**, as `workspace.data_source.moved`; it was filed
  only under the destination. It names the versioned graph that moved (`graphId`), as
  `workspace.datasource.moved` did (`graph_id`); those older events still show in history.
- **`POST /api/v1/views/` checks the data source belongs to the view's workspace**, as the import
  already did: a view naming a source in another workspace is refused with a 422.

### Security

- A move of a source with views fails closed like every `workspace:admin` route: a session whose
  revocation can't be checked gets a 503. Answering, cancelling or undoing a transfer requires
  `workspace:admin` somewhere before the transfer is looked up.
- A preview, request or move naming a workspace you couldn't find answers 404, as for one that
  doesn't exist; a preview would otherwise name its sources and people.
- A view can't be created in the workspace its source is leaving: creating one holds the source's
  row, so a concurrent move either takes the new view along or has finished and the view is
  refused.
- API keys can't reach any of these routes.
- A restricted source going to a workspace open to everyone, where anyone who joins reads it, is
  flagged in the preview, as opening a workspace that holds one is. It's a warning, not a refusal,
  and part of what the preview's token covers: a destination that opens after you read the preview
  sends you back to it.

### Resilience

- A retried move, request, answer or undo whose first try went through (its response lost) gets
  that result for ten minutes, instead of an error; so does a second click queued behind the first.
- The version store is written first and put back if the rest of a move fails; a move whose
  commit landed, though its answer was lost, leaves it where the source now is. If putting it back
  fails too, the reaper re-files the graph, with its forks, under its source's workspace — as it
  does for graphs left behind by moves made before graphs moved with their sources — once no job
  runs on them. A source being moved is skipped and looked at next time.
- Answering a request and expiring it never race: whoever holds the request decides it, once.
- Deleting a source while a move, undo or accepted request of it is in flight waits for that,
  then finds the source gone from the old workspace (404), instead of trashing or destroying it
  where it went and leaving its graph live there.

### Performance

- A move writes each view's history in bulk and counts who loses access per person or group, never
  per person per view. Measured on Postgres, 5,000 views move in 1.3 s and 50,000 in 9.5 s.
- Moves, accepts and undos get two minutes (`HTTP_TIMEOUT_DATA_SOURCE_MOVE_SECS`, default 120)
  rather than the 30-second default, and the browser waits 150 seconds for them
  (`VITE_TIMEOUT_DATA_SOURCE_MOVE_MS`) so the server's answer always arrives. A source with more
  than 50,000 views is refused up front.
- Transfer lists return at most 200 rows.

### Upgrading

- **Run the upgrade job.** Migration `20261020_1000_ds_transfers` adds `data_source_transfers`,
  the record of every move and request, with one open request per data source, and allows a view
  activity entry to say `moved`. Downgrading removes the table and those entries.

### Known limitations

- File uploads in progress for the source when it moves have to be started again.
- API keys limited to the old workspace no longer reach the moved views; keys that name the source
  or a view follow it.
- A source with more than 50,000 views (trash included) can't be moved in one go.
- A layout template shared only in the old workspace stays there: views that use it keep working,
  but people in the new workspace can't open the template.
- The picker on **Add Source** doesn't count views that read a source as the workspace's default,
  so it may offer a move the server then refuses, saying why.

---

## [Unreleased] — Follow a workspace's graphs and their history from a script

### Added

**For integrators: a workspace's graphs, and which are versioned.**
`GET /api/v1/admin/workspaces/{ws}/data-sources` takes `providerId` to list one provider's graphs,
and `include=versioning` to add each one's version control:
`{enabled, graphId, kind, mainHeadCommitSeq, mainHeadCommitId, mainHeadCommittedAt}`.
`mainHeadCommitSeq` is a change watermark — a graph's history has something new only when it
moved — so one call per workspace tells a script which histories to read. `enabled` stays `false`
while version control is still being turned on, so a `graphId` it hands out never vanishes.

**For integrators: a commit log you can walk end to end.**
`GET /api/v1/{ws}/versioning/graphs/{graph_id}/commits` takes `before` and `after`, exclusive bounds
on `commit_seq`, and answers `hasMore` and `nextBefore`. A walk never skips or repeats a commit
while new ones land, and `after` fetches only what is new. Every field of a commit is now described
in the API explorer.

**Graph Metadata & History API**, a new page on the integrators' reading path: every field of both
answers, every kind of commit, what a script can rely on, and a polling loop that keeps a copy in
step.

### Changed

- The log of `main` stops at `main`'s head. It no longer shows the import commit of a "turn on
  version control" that hasn't finished — or failed.
- On the commit log, `before`/`after` with `offset`, or on a view's history across drafts, answer
  `400`.
- Data-source answers carry `versioning`, `null` unless asked for.
- The `workspace.datasource.moved` event names the versioned graph that moved with the source
  (`graph_id`).

### Fixed

- A graph in the trash still answered its routes by id — history, state, drafts and reviews, even
  while its purge ran. It now answers `404` until its data source is restored.
- Moving a versioned data source left its version history behind: the source read as external in
  its new workspace, and deleting it later left its graph standing for good. The history now moves
  with it, forks included; when a move waits, and what it answers, is under Versioning Stage 2 →
  Upgrading.

### Security

- After a move, a versioned data source's history, state, drafts and reviews stayed readable by
  the members of its **old** workspace, through the versioning routes. They now answer only in the
  workspace the source lives in.

### Upgrading

- Nothing to run. When the versioning worker's bootstrap lane starts, and every 15 minutes after
  (`GRAPHVER_REAP_POLL_SECS`), its reaper files each graph that an earlier move left behind, with
  its forks, under its data source's workspace — and puts it in the trash if its source is there.
  A graph a job is still pending or running on is filed on a later pass, once the job ends.

### Known limitations

- No push notification of new commits yet: poll the data-source list and compare
  `mainHeadCommitSeq`.
- The list answers for one workspace at a time, and a key limited to particular data sources
  can't call it; `GET /api/v1/{ws}/versioning/resolve?dataSourceId=` finds each source's graph.
- The data-source list doesn't fill in its aggregation fields; a source's readiness
  (`GET /api/v1/admin/data-sources/{id}/readiness`) has them.

---

## [Unreleased] — Access that looks after itself once it's granted

### Added

**Hear before your access ends, and ask to keep it.** Time-limited access to a workspace is
announced in your Inbox before it ends — a week ahead for access granted for more than two weeks,
two days ahead for shorter access, once per end date; a day or two of cover isn't announced. On
**My access**, **Ask to keep it** beside the grant sends its admins and stewards a request tied to
it; they choose how much longer (30 days unless they pick 7, 90 or no end) and the same grant is
extended. An admin can also move a grant's end from the **Members** tab — **Change** beside its
**Expires in …** badge — which answers such a request.

**People hear about changes to their access.** Your Inbox tells you when someone adds you to a
workspace (at which level, until when, and whether as an exception), removes you (and whether
that leaves you any way in), or changes when your access ends.

**Requests don't sit unanswered.** After three days a waiting request is brought up again with the
workspace's admins and stewards; after a week it goes to the Org Admins. The **Requests** tab says
**Waiting N days**, and **Sent to the Org Admins** once it has.

**Open and closed workspaces.** A workspace's admins choose how people ask, under **How people get
in → How people ask**: **Approvers decide** (as before), **Open to everyone** — anyone joins as a
Viewer at once, and more is still asked for — or **Closed to requests**, where admins add people
themselves. Find a workspace offers **Join** on open workspaces and says **Not taking requests** on
closed ones; **Request access** starts with **Join now** or says who to ask. A joined grant reads
**Joined** wherever access is listed. A workspace its identity provider controls can't be open.

**Access reviews.** On the **Members** tab, an admin starts a review of the grants made in the
workspace — people's and teams' — due in 7, 14 or 30 days, and keeps or removes each, seeing how
it came about, when it ends and when the person last signed in. Removing takes the access away at
once and tells the person why; people let in by the identity provider or an organization-wide role
are counted, not reviewed. A review completes once everything is decided, downloads as a CSV, and
one past its due date is flagged to the workspace's admins. Nothing is ever removed automatically.

**Join a workspace, in Getting started.** Someone who can't create a workspace now starts with
**Join a workspace** — Find a workspace while it's on, My access while it's off — ticked off once
they're in one.

### Changed

- **Exceptions end on their own** once the identity provider grants the same access, at the
  person's next sign-in. An exception for the role a group grants becomes that group's grant —
  no gap — and one the groups' roles already cover is ended. The person and whoever granted it
  hear about it, and a request to keep it closes as approved.
- `GET /access-requests/requestable-roles` returns `{roles, requestPolicy, joinRole}` instead of a
  bare list.
- **Exceptions are the admins', and they always end.** Only a workspace's admins let someone in
  around its identity provider — stewards point people to the group — and an exception needs an
  end date, 90 days away at most. Keeping one going, from a request to keep it or with **Change**,
  confirms it as an exception again with a new end; those requests, and their reminders, go to the
  admins only.
- **Letting someone in says what it opens.** Answering a request and **Add member** list the
  workspace's data sources, restricted ones first: any role reads all of them. Choosing **Open to
  everyone** says the same — a joiner reads restricted sources too — and, for a workspace hidden
  from Find a workspace, that anyone with a link can still join. These warn; the admin decides.

### Security

- **Only a workspace's admins change whether a data source is restricted.** The mark is what
  stops members publishing views over a source to everyone, but any member who could edit the
  source could clear it, then publish. Changing it now needs `workspace:admin` (403 otherwise);
  everything else about a source is still a member's to edit.

### Fixed

- An exception that had lapsed no longer keeps the identity provider's grant of the same role out
  for good: the provider couldn't add its own binding while the exception's row held the role.

### Upgrading

- **Run the upgrade job.** Migration `20261019_1600_access_life` adds
  `workspaces.request_policy` (every workspace starts as **Approvers decide**),
  `role_bindings.expiry_reminded_at`, `access_requests.binding_id`, `reminded_at` and
  `escalated_at`, and the `access_reviews` and `access_review_items` tables. It waits at most 5
  seconds for a lock and can simply be run again.
- The reminders run in the control plane (or the all-in-one process), hourly. Time-limited access
  already ending within a week is announced on the first pass, and requests already waiting more
  than three days — or a week — are brought up on it too.
- Downgrading drops the access reviews and every workspace's request policy; requests to keep
  access become ordinary requests for the same role.
- Exceptions granted before this release keep the end they had, or none: find any without one
  with an access review, or give it one with **Change**.

### Known limitations

- Reminders are Inbox messages only; nothing is emailed.
- Requests waiting on the identity provider aren't brought up: IT has them.
- In a workspace its identity provider controls, memberships of teams (groups managed in {brand})
  bound there still aren't policed; an access review is the way to go through them.

---

## [Unreleased] — Find a workspace, ask to join it, and see how every grant came about

### Added

**Find a workspace.** A new tab on **Workspaces** lists your organization's workspaces: what each
is for, how many people and data sources it has, who answers its requests, how people get in, and
its admins' note for people asking — with search, a filter (**All**, **Not yours yet**, **Yours**,
**Requested**) and a summary banner. Each card says where you stand: **Open**, **Waiting for
approval**, **Waiting on your identity provider** or **Request access**. It sits behind a new
switch, **Find a workspace** (`workspaceDirectoryEnabled`, **Administration → Features**), which is
off until an administrator turns it on, and a workspace's admins can keep theirs out of it. Someone
in no workspace who can't create one lands on it from **Workspaces**, and the Dashboard welcomes
them with how to join one instead of onboarding written for administrators.

**Ask to join, in one dialog.** **Request access** — on a directory card, on the page a link to a
workspace you can't open shows, on the **Access denied** card and after your access is removed —
opens a guided dialog: the level you need in plain words (**View**, **Contribute**, **Engineer the
data** or a level your organization defined; ones you hold are marked), why (under the workspace's
note), and what happens next. You hold one open request per workspace; asking again shows it.
Follow it on **My access** — **Waiting for approval**, **Waiting on your identity provider** (with
the group to ask IT for), **Approved** (what you were granted, by whom, and their note),
**Declined** (with the reason) or **Withdrawn** — and withdraw it while it's open. Answers arrive in
your Inbox, and an approval applies at once: your sessions are signed back in with the new access.

**Workspace stewards.** A new built-in workspace role, **Workspace steward** (`workspace_steward`),
is a member who also lets people in: they answer requests and add people as **Workspace viewer** or
**Workspace member** from the **Members** tab. Its permission, `workspace:members:add`, can go on
custom roles too, and `workspace:admin` implies it. Removing people, binding groups and changing
how people get in stay with admins.

**Answer requests in one place.** Approvers get a **Requests** tab on **Workspaces**, with a count,
listing the open requests across every workspace they answer (**All** keeps the history); a
workspace's **Members** tab shows its own above the members. New requests reach the workspace's
admins and stewards in their Inbox, or the Org Admins when it has neither. **Review** offers what
the workspace allows: **Grant a role** — what was asked for, or another level within what the
approver may grant, with no end date or for 7, 30 or 90 days — or **Add to a team** whose every
role the approver could grant. **Deny** takes a reason the requester sees. Nobody answers their own
request.

**Workspaces your identity provider controls.** On the new **How people get in** card (**Members**
tab, admins only), a workspace can say its membership follows identity-provider groups. Its
requests are then answered by **pointing to a group** that an access-mapping rule maps into the
workspace: the requester is told which group to ask IT for, and the request closes itself —
telling them and the approver — when a sign-in brings the access. Letting someone in without the
group is an **exception**: granted for 30 days unless the approver chooses otherwise, and labelled
wherever access is listed; **Add member** asks for it to be ticked too. The same card lists the
workspace in Find a workspace or hides it, and holds the note for people asking.

**How every grant came about.** **People with access**, **My access** and **Administration →
Permissions → By user** mark each grant **Added directly**, **Approved request**, **Exception**,
**Identity provider** (with the groups and provider), **Team** or **Organization-wide**, with who
and when on hover. **People with access** also lists, and counts, the Org Admins and Super Admins
who reach every workspace.

**For integrators.** New: `GET /api/v1/workspace-directory` (behind the switch),
`GET /api/v1/access-requests/requestable-roles?workspaceId=`,
`POST /api/v1/me/access-requests/{id}/withdraw`,
`GET /api/v1/admin/access-requests?status=open|all&workspaceId=`,
`POST /api/v1/admin/access-requests/{id}/route` and
`GET /api/v1/admin/workspaces/{id}/members/grant-options`.
`POST /api/v1/admin/access-requests/{id}/approve` takes `role` or `groupId`, `expiresIn` or
`expiresAt`, `exception` and `note`. Workspaces carry `directoryListed`, `accessMode` and
`accessNote`; access requests carry the decision (`grantedRole`, `grantedGroup`, `idpGroup`,
`idpProvider`, `idpException`, `accessExpiresAt`, `fulfilledAt`); access grants carry
`provenance`. The activity log adds `rbac.access_request.withdrawn`, `.routed` and `.fulfilled`.

### Changed

- **The Members tab opens to stewards** (`workspace:members:add`), as do
  `GET`/`POST /api/v1/admin/workspaces/{id}/members` and `/members/effective`. Revoking, changing an
  end date and the revoke preview still need `workspace:admin`.
- **Add member** picks people from the directory for anyone who isn't a Super Admin — the list used
  to stay empty for them — and offers only the roles the caller may grant. Adding someone whose
  earlier grant had ended gives it back, and in a workspace its identity provider controls, adding
  a person needs `exception: true`.
- **Approve** grants only what the approver may grant, refuses requests for roles that run the
  workspace or let others in, and makes a lapsed grant current — it used to mark the request
  approved and leave the person without access.
- **A workspace's request list** (`GET /api/v1/admin/workspaces/{id}/access-requests`) returns open
  requests by default — waiting for approval or on the identity provider — where it returned
  pending ones.
- **The Access denied card's request form** is the new dialog; the old one couldn't list roles for
  most people.
- **A requester sees a workspace's name** only if they can open it or it is listed in Find a
  workspace while that is on — on the request, in the Inbox and on My access.

### Fixed

- The activity log names the workspace of an access request; it read a key the events never
  carried.
- Analytics' access-friction backlog counts requests waiting on the identity provider as open, and
  leaves withdrawn ones out of the wait.
- Deleting a workspace declines its open access requests ("The workspace was deleted") instead of
  leaving them waiting.
- My access no longer lists grants that have ended.
- A link to a workspace you can't open says so, and offers **Request access**; the page used to
  show its loading skeleton for good, and **Access revoked** could never appear either.
- My access no longer flashes an **Access denied** card at people who can't read the permission
  catalogue — most people — on every visit.

### Upgrading

- **Run the upgrade job.** Migration `20261019_1000_ws_access` adds `workspaces.directory_listed`,
  `access_mode` and `access_note`; the decision columns and the `awaiting_idp` and `withdrawn`
  statuses on `access_requests`; `access_request_id` on `role_bindings` and `group_members`, and
  `role_bindings.idp_exception`; and the `workspace:members:add` permission (granted to Org Admin
  and Super Admin too) with the **Workspace steward** role. Where one person has several pending
  requests for the same workspace, the newest stays and the rest become **Withdrawn**, before an
  index allows one open request each. It waits at most 5 seconds for a lock and can simply be run
  again.
- **Find a workspace is off.** Turn it on when you're ready for everyone who can sign in to see
  every workspace's name, description and approvers — except those their admins hide. Hide
  workspaces whose names are sensitive first.
- Before switching a workspace to **Through your identity provider**, write an access-mapping rule
  that reaches it; without one, every answer is an exception.
- Downgrading turns requests waiting on the identity provider back into pending ones and withdrawn
  ones into denied; the steward role is removed only when nothing is bound to it.

### Known limitations

- Exceptions don't end when the person later joins the group: remove them from **People with
  access** once the group has caught up.
- In a workspace its identity provider controls, memberships of teams (groups managed in {brand})
  bound there aren't policed.
- Pointing to a group needs an access-mapping rule for the workspace and a single sign-on sign-in;
  the approver is warned about someone who has never signed in that way, not stopped.
- Find a workspace lists every workspace that isn't hidden, to everyone who can sign in; it can't
  be narrowed to some groups.

---

## [Unreleased] — Layout templates: reuse a Context View's layers, for yourself, your team or everyone

### Added

**A Templates library.** **Templates** in the sidebar holds every layer layout you can start a
Context View from: the built-ins that ship with {brand}, your organization's, your workspaces', your
own and the ones shared with you. Tabs count each collection (**All**, **Mine**, **Shared with me**,
**Workspace**, **Organization**, **Built-in**); search covers names, descriptions and layer names;
categories and sorting (recently updated, most used, A–Z) narrow the rest. Each card shows the
layout's columns in their colours, who it is for, who made it and how many of the views you can open
were built from it, and offers only what you may do with it. Open one for every layer — its entity
types, rules and groups — who can use it, and the views built from it. A banner at the top sums up
the library, like the ones Explore and Workspaces open with: templates, the views using them, this
week's updates, your favorites and, for managers, the requests waiting on them, each tile one click
from what it counts.

**Make, edit and duplicate in a guided studio.** **New template** starts blank, from another
template or from one of your Context Views; then name it, shape its layers (order, colour, icon,
description, and the entity types each column collects, suggested from your semantic layers),
choose who it is for and check it before saving. A view's layers can also be kept as a template
from the Context View's import/export menu (**This view → Save layers as a template…**), the
Explorer card's menu and the view wizard's Layout step. A template keeps a view's structure and
never the entities it placed: column anchors, hand placements and exact-URN rules stay behind.

**For yourself, a workspace, the organization — and teams.** A **Personal** template is yours; a
**Workspace** template is everyone's in that workspace; an **Organization** template is everyone's,
curated by people with the new **Manage templates** permission (`system:templates:manage`, held by
Super Admins and Org Admins, and delegable). Share a personal or workspace template with
people or groups — a share with a group is how a team gets its own — to use it or also edit it;
they find it under **Shared with me** and hear about it in their inbox. Administrators do not see
anyone's personal templates: a template is a layout, not data, and there is nothing behind it to
audit.

**Built-ins belong to the product.** Seven ship — Data Engineering Flow, Analytics Pipeline, Data
Mesh, ETL Classic, Medallion, Source to target and Data flow — refreshed by every upgrade and
read-only: duplicate one to change it. A template manager can hide one for everyone, and bring it
back with **Show hidden built-ins**.

**Use template.** From a card, a template's details or the Dashboard, **Use template** opens the
view wizard with its layers on the Layout step. That step offers the whole library beside what your
data suggests and says how well each template fits ("Matches 3 of 4 layers"); applying one keeps
every structural field, resolves its entity types to your semantic layer's spelling and names the
types it couldn't match, instead of leaving columns silently empty. The new view records where it
started — its details read **Layers started from …** — and the template counts the views built from
it.

**Delete, with Undo.** Deleting a template first says how many views were built from it (they keep
their layers) and who loses it, and can be undone for a few seconds afterwards: it comes back with
the same shares.

**Versions, and updates that reach the views built from a template.** Changing a template's
layers makes a new version — the studio asks **What changed?** and can tell the people whose views
were built from it — while a rename does not. Every version stays readable: a template's details
list them with their notes, compare any with the current one, and let its editors **Restore** one.
A view records the version it was built from, and each of its columns the template layer it came
from, so when the template moves on, people who can edit the view see **v3 available** and can
**Review update**: what only the template changed is taken, what only the view changed is kept,
both-changed fields keep the view's value unless you choose the template's, and a layer holding
placed entities or edited in the view is never dropped unless you say so. **Apply** saves a version
of the view (*Template update applied*) with **Undo**; **Keep my layers** marks it up to date.

**Featured, favorites and recently used.** Template managers feature built-ins and organization
templates; the library opens on a **Featured** shelf and a **Recently used** one (the templates you
last built a view from), and the Dashboard lists featured templates first. A heart makes a
template one of your **Favorites**, a new tab.

**How well each template fits your data.** **Fit for** puts a ring on every card — how many of its
layers find their entity types in a workspace's data, starting with the active one — and **Best
match** sorts by it. **Recently used by me** is a sort too.

**Offer a template to everyone.** The owner of a personal or workspace template (or anyone who may
change who can use it) can ask for it to become an Organization template. Template managers hear
about it, may read it until one of them answers — from its details or the new **Requests** tab —
and approve it (it becomes theirs to look after) or decline it, with a note for whoever asked.

**A workspace's default template.** A workspace admin can make a built-in, an organization
template or the workspace's own the one its new views start from. The wizard opens with it
applied and offers **Start empty instead**; the template's card reads **Default · Finance**.

**Templates as files.** **Export as file** saves a template's layout — name, description, category
and layers, nothing more — as `<name>.layout-template.json`; **Import** on Templates (or
`/templates?import=1`) reads one, shows its layers and how they fit your data, keeps a name your
library already has apart, and asks who it is for.

**Preview with real data.** The studio's Layers and Review steps can fill each column with a few
real entities from a workspace you can read, placed the way a view built from the template would
place them, with how many there are in all.

**Faster to find and to shape.** On Templates, `/` searches, `n` starts a template, `i` imports
one, the arrow keys move between cards, `Enter` opens one, `u` starts a view from it, `f` makes it
a favorite and `?` lists them all. In the studio a layer moves by its handle — dragged, or
`Alt`+`↑`/`↓`. The command palette offers **New layout template**, **Import a layout template**
and **Browse templates**.

**One switch for all of it.** **Layout templates** (`layoutTemplatesEnabled`), under
**Administration → Features → View Modes**, turns templates on or off for everyone. It ships on.
Off, **Templates** leaves the sidebar, the Dashboard, search and the command palette, the View
wizard offers only the layouts the data suggests, **Save layers as a template** and template updates
disappear from views, and the server refuses every template route and
`PUT /api/v1/views/{id}/template-version` (`403`, `feature_disabled`). Nothing is deleted: views built
from a template keep their layers, and turning it back on brings every template back as it was.

**The API.** `/api/v1/layout-templates` lists the templates you can use (`includeHidden` adds the
hidden built-ins, for managers), reads, creates, edits (partially; changing who can use one needs
rights over its current audience and the new one), deletes and restores them, hides or shows a
built-in, and manages shares. It also lists and restores versions (`/{id}/versions`), features
(`PUT /{id}/featured`), favorites (`POST|DELETE /{id}/favourite`), and handles requests to offer a
template to everyone (`POST|DELETE /{id}/promotion-request`, `…/approve`, `…/decline`,
`GET /promotion-requests`). A template carries `version`, `featured`, `isFavourite`, `lastUsedAt`,
`defaultFor` and, for those it concerns, `promotionRequest`. `PUT /api/v1/views/{id}/template-version`
marks a view up to date with its template; `PUT /api/v1/admin/workspaces/{id}` takes
`defaultLayoutTemplateId`. Every change is recorded in the activity log
(`visualization.layout_template.*`). API keys can't call these routes.

### Changed

- **The Dashboard's template section** shows the library's most used templates, each one click from
  a new view, with **Browse all**. A template in search results opens the template, instead of
  scrolling the Dashboard. The onboarding step **Start a view from a template** opens the library
  and is ticked when a view is created from one.
- **Creating a view keeps `contextModelId` only when its creator can use that template**; any other
  id is stored as none, where it used to fail on the database's foreign key. A view built from a
  template also records `contextModelVersion`.
- **A view's `contextModelName`** no longer names a deleted template, or someone else's personal
  one, and the Explorer card no longer shows a template's name where the view's semantic layer
  belongs.

### Removed

- `GET|POST|PUT|DELETE /api/v1/admin/context-model-templates` and
  `GET /api/v1/{ws_id}/context-models/templates[/{template_id}]` — use `/api/v1/layout-templates`.
  The workspace route returned every template whatever its workspace, and API keys could read
  templates through it; they no longer can.

### Upgrading

- **Run the upgrade job.** Migration `20261018_1200_layout_templates` adds
  `context_models.system_key`, `deleted_at` and `deleted_by` with a unique index on `system_key`,
  lets `resource_grants` hold `layout_template` shares, and grants `system:templates:manage` to
  Super Admin and Org Admin. Every existing template becomes an Organization template, and the four
  the old seeder wrote become built-ins (for each name, its oldest row). It waits at most 5 seconds
  for a lock; if it gives up, nothing has changed and you run it again.
- On start, the server adds the three new built-ins and refreshes the others. A built-in someone
  hid stays hidden.
- Migration `20261018_1300_tpl_lifecycle` adds template versions (`context_models.version` and
  `layout_template_versions`, with version 1 recorded for every existing template), favorites
  (`layout_template_favourites`), the columns for requests to offer a template to everyone,
  `views.context_model_version` (1 for views already built from a template) and
  `workspaces.default_layout_template_id`, and lets a view version's source be `template`. Like the
  migration before it, it waits at most 5 seconds for a lock and can simply be run again.

### Known limitations

- Deleted templates are kept — for Undo, and for the views that name them — and never purged.
- The shares of a deleted workspace's templates stay in `resource_grants`, as a deleted view's do.
- The studio edits layers; rules and logical groups are kept as they were authored on the canvas.
- Entity types match by name: a template written for another semantic layer fits only where the
  type names agree, and the wizard says which ones don't.
- Someone whose share of a workspace template was taken away may still be told about its next
  version; nobody is told about a personal template's.
- Applying an update to a view is two requests. If the second fails, the view has the new layers
  but still offers the update: review it again (there is nothing left to change) or **Keep my
  layers**.
- The live preview shows at most 6 entities of each of 8 entity types.

---

## [Unreleased] — The Dashboard, Workspaces and Administration quote the same numbers

### Added

- **The Dashboard's cards show how their numbers moved.** Each carries a 30-day sparkline and its
  change ("+3 in 30 days"), from `GET /api/v1/admin/workspaces/summary/trend` (the summary's totals
  day by day, a shared graph counted once). A click opens what is behind the number: sources ranked
  by size, with their status and **Refresh stats** for those who run them; the most favorited,
  recently updated and your recent views; workspaces; semantic layers.
- **Needs attention.** For people who can read profiling and turn it on, the Dashboard lists the
  worst open findings — a source far outside its usual movement, a vanished type, a silent source —
  with **Open** and **Mark seen**. It's off by default, because the Dashboard is where business
  users land: **Preferences**, a new page in the profile menu, turns it on for that browser.

### Fixed

- **One set of numbers.** The Dashboard, **Workspaces** and **Administration → Global Overview**
  now read one server summary (`GET /api/v1/admin/workspaces/summary`), so they agree on workspaces,
  data sources, entities, relationships and views. The Dashboard used to count workspaces and
  sources from a list loaded once at sign-in, take every workspace's views from whichever workspace
  was active, and add up graph sizes its own way.
- **A graph used by several workspaces is counted once** in the totals, and the overview says so.
- **Views are the views you can open**, counted exactly as the Explorer counts them — in total, per
  workspace and per data source.
- **A source still being measured** is left out of the sums and shown as *counting…*; the totals
  fill in on their own.
- **Paused sources no longer read as active** ("3 of 4 sources active"), and the hard-coded
  "· 1 active" is gone.
- **"Data Assets" is now "Data Sources"**, with its entities and relationships beneath — the same
  figures as Administration's.
- **Large numbers read the same everywhere**: 1,500 is "1.5k" on every page (the Workspaces list
  said "2k"), and 999,999 is "1.0M", not "1000k". A real zero reads "0"; a dash now means a source
  is still being counted.
- **When the overview can't be loaded**, Administration says its counts are unknown instead of
  showing zeros.
- **Reset to default keeps a built-in role's permissions.** Resetting Super Admin, Org Admin or Org
  Auditor dropped **Analytics**, **Publish views** and (Super Admin) **SSO hosts**, and those roles
  read as **Customized** when nobody had touched them.
- **The workspace list's view counts** are the views you can open; they counted every view.
- **Analytics' "Context models" is now "Layout templates"**, counting the templates people made —
  not built-ins, not deleted ones.

### Changed

- **Org Admins and Org Auditors see every workspace** — in the workspace list, on
  workspace pages and in the totals — not only the ones they are bound to, matching what their roles
  already let them do there.
- **Your business areas shows four workspaces at a time** — one full row on a wide screen, two rows
  of two on a laptop — instead of six that left the last row half empty.

### Upgrading

- A built-in role that was reset to default before this release lacks the permissions above and
  now reads **Customized**: choose **Reset to default** again to restore them.

---

## [Unreleased] — API keys: scripts and services that act as you, limited to what you choose

### Added

**API keys.** Anyone can create a key under **Account → API keys** (or **API keys** in the menu
under their avatar) that lets a script or a service call the API as them — people who sign in
through an identity provider and have no password included. A key reaches everything its owner
can, or only chosen workspaces, views and data sources, and may read, or read and change, views
(with or without publishing to everyone) and data. On anything it reaches it may do what its owner
may do there at that moment, never more: access taken from a person is taken from their keys
within 30 seconds.

**Made in five guided steps.** **Purpose** starts from the job — *Read data for reporting*, *Load
data and signal refreshes*, *Publish views from CI* or *Custom* — and names the key; **Reach**
recommends the narrowest choice; **Permissions** says what each level lets a script do;
**Safety** sets the expiry (shown as a date; never only where the deployment allows it) and
networks, offering the address you are calling from; **Review** shows how exposed the key would be
and what it could do right now, checked by the server exactly as creating it is
(`POST /me/api-keys/preview`, which creates nothing). Creating, rotating or renewing a key asks for
the password, or for a sign-in the identity provider dated within the last 15 minutes — or, through
an Enterprise gateway, the gateway's word that the company sign-in is still live. The key is
shown once, with snippets for cURL, Python, JavaScript and `.env`, and the page waits for its first
call.

**Every key, at a glance.** Each key is a card: its status, what it reaches, when it expires,
when and from where it was last used, and its requests per day over two weeks. Open one for what it
can do right now per workspace, view and data source, 30 days of use with refusals and errors, and
the key it replaced or was replaced by. **Edit** renames a key or says what it is for; **Rotate**
makes a new token with the same access and keeps the old one working for up to a week (a key is
replaced once); **Renew** gives an expired key a fresh token; **Revoke** ends it at once. Ended keys
stay listed for 90 days.

**Scripts send one header.** `Authorization: Bearer nxpat_…` replaces the cookie jar, the CSRF
header and renewal. `GET /api/v1/api-keys/self` says what a key is and when it stops working;
`DELETE /api/v1/api-keys/self` revokes it, for whoever holds it, even when it is paused or expired;
and every answer carries `X-API-Key-Expires-At`. Keys are for the data plane — views, graphs,
version control, data-source signals and jobs. The API reference marks each operation a key may
call, and every other route answers `403 api_key_not_allowed`.

**Paused, not forgotten.** The keys of someone who signs in through an identity provider pause when
they haven't signed in there for 30 days, and resume at their next sign-in, so the keys of someone
who has left stop without anyone remembering them. A suspended account's keys stop at once.

**Administration → API keys** opens on counts that filter the list — active, expiring within 7
days, never expiring, unused for 90 days, paused — with tabs for every status, search by key or
owner, and sorting by name, last use, expiry or creation. Open a key for its owner, access, usage,
lineage and everything it did (**Its activity**); revoke it with a note its owner sees, or all of a
person's; **Export CSV** downloads the list as filtered, up to 10,000 keys. The access drawer on
**Administration → Users** links to a person's keys. Seeing keys needs `system:audit:read`;
revoking needs `system:users:manage`. Four switches under **Administration → Features →
Authentication** govern keys: **API keys**, **Longest an API key may live**, **Pause keys of
people who stop signing in** and **Accept a fresh sign-in round trip for API keys** — off by
default, it lets people on portal connections, which can't date a sign-in, make keys.

**Enterprise gateway users make keys with nothing to switch on.** When this server can reach the
gateway (server exchange with an ambient token), creating or rotating a key asks it, then and
there, whether the company session behind the request is still live: confirmed makes the key, ended
signs in through the gateway again without leaving the page, and no answer makes nothing (`503
gateway_unreachable`; try again). No database connection is held while the gateway answers. Where
only the browser reaches the gateway, a sign-in through it in
the last 15 minutes counts, and an older one signs in through it again the same way. The request is
sent again only if the same person is still signed in. Every key's record says how it was
confirmed.

**Reminders and alerts.** A key's owner hears in their inbox a week before it expires, when an
administrator revokes it (with their note), and when a revoked key is presented again or a key is
used from a network it isn't limited to — even when it only asks about itself.

**Key traffic on your dashboards.** `api_key_requests_total{outcome}` on the API's `/metrics` counts
every request made with a key: accepted, or the code it was refused with. A wave of paused keys, a
stranger guessing tokens or key checks failing can now raise an alert, and Observability suggests
three. The count is never per key, so the series stay bounded; each key's own use is under
**Administration → API keys**.

### Changed

- **The API Guide leads with keys.** It, and the search and versioning references, show the key
  first and say which routes still need a password session. Scripts that sign in with a password
  keep working unchanged.
- **Sign out everywhere** and **End sessions** say that API keys keep working, and where to revoke
  them.
- **`publish_view_library.py` takes an API key.** With `SYNODIC_API_KEY` set, the view library
  publisher checks the key and sends it instead of signing in, so it works where password sign-in
  is off. The key is read only from the environment, never from the command line. Without one, it
  signs in with an email and password as before.

### Security

- **A graph import no longer rewrites a view its caller can't edit.** An import's `?viewId=` made
  the import rewrite that view's layout, while the route checked only that the caller could manage
  the data source — so it reached any view on the platform. The view must now be live, in the
  import's workspace, and editable by the caller (`create_import`, `complete_import_upload`).
- **Everything a key does is attributed.** Every change made with a key is on **Administration →
  Activity** with its owner as the actor and the key named — filter by the key, or open **Its
  activity** on it — including what the control plane does for the request; an aggregation run a
  key starts is recorded as started through the API. The access log records `authMethod=api_key`
  with the key's id. Creating, renaming, rotating and revoking keys, and keys refused or misused,
  are in Activity under Identity and on the owner's **Recent activity**.
- **A search can't read a view its caller can't open.** A view named in a search's body
  (`/graph/search/advanced`, `/graph/search/explain`) was used without checking the caller could
  open it, and `explain` returned its roots, types and layers. It now needs the same access as
  opening the view.
- **A job's event stream belongs to its data source.** `GET /admin/data-sources/{ds}/aggregation-jobs/{job}/events`
  streamed any job named in the path, whatever data source the caller was checked against. A job
  of another data source is now `404`.
- **A draft is reached through its own graph.** A merge preview and a draft's view changes
  (`/versioning/graphs/{graph}/branches/{branch}/merge-preview`, `/view-changes`) did not check that
  the draft belonged to the graph in the path, or that the caller could read it. Both now do.
- **Signing in through an identity provider proves when.** The session records whether the
  provider itself dated the sign-in (`auth_time_proven`), and keeps that through every renewal. A
  sign-in it re-issued silently, or dated too long ago to use, does not count as a fresh one, and
  only OIDC and SAML can prove one: a portal's `auth_time`, which it maps from its own payload,
  never does. The session also names the provider it came from (`idp`), so a confirmation is asked
  of that provider.
- **A password confirms a key only while password sign-in is on.** With **Passwords** switched off,
  a password session — including one opened through the emergency window or the Super Admin
  outage door — can't create, rotate or renew a key: refused before the password is checked
  (`step_up_unavailable`, reason `passwords_off`), so a key never outlives the emergency it was
  made in. The create form says so up front.
- **A break-glass account holds no keys.** Like a cloud account's root user, the account kept for
  when nobody else can sign in shouldn't have anything running as it: a system account can't
  create, rotate or renew a key, however it signed in (`step_up_unavailable`, reason
  `system_account`), and keys it made before it was marked stop while it is one
  (`api_key_owner_inactive`) and work again if the mark is removed. Nothing is revoked. The
  inventory's **Owner suspended** tab is now **Owner inactive**. The seeded administrator is
  marked on a fresh install, so make keys from a personal account.
- **Nothing waits on an identity provider that is down.** While the reachability prober has the
  session's provider confirmed down, creating, rotating or renewing a key through it is answered at
  once — `503 idp_unreachable` with `Retry-After`, and no sign-in link — rather than asking a gateway
  that can't answer (holding the request for up to 10 seconds) or
  sending the person to an error page or the sign-in page's password doors. The create form says so
  up front, and **Sign in to resume** is hidden until the provider is back. A sign-in the provider
  proved in the last 15 minutes still counts.
- **With Passwords off, a password is no way back in.** A key pauses when its owner has no way to
  sign in; an owner with no single sign-on identity now has none while **Passwords** is switched
  off — the emergency window closes, so it doesn't count — and their keys pause
  (`owner_reauth_required`) until passwords come back on or they sign in through single sign-on.
  Nothing is revoked. Requests read the switch from the cached sign-in posture, within 30 seconds;
  a server that can't read the posture and has none cached takes passwords as on. The owner's page
  and the inventory show the keys as paused.
- **Secret scanners can stop a key being committed.** The API Keys guide gives the pattern every
  key matches, `nxpat_[0-9A-Za-z]{38}`, to add to GitHub secret scanning with push protection,
  gitleaks or GitGuardian. A test keeps it matching what the server issues. The guide also says a
  key is read only from `Authorization`, so a proxy that sets or strips that header stops keys.

### Upgrading

- **Run the upgrade job.** Migrations `20261012_1000_api_keys` and `20261013_1000_api_key_usage`
  add the `api_keys` and `api_key_usage` tables; `20261013_1100_merge_api_keys`,
  `20261014_0600_merge_key_filters` and `20261014_1100_merge_sso_keys` join them to `main`'s chain;
  `20261013_1300_api_key_scale` indexes `user_identities (user_id, last_login_at)` and a key's
  successor; and, last, `20261014_1200_aal_api_key` adds `auth_audit_log.api_key_id` and a partial
  index on it (`20261013_1200_activity_api_key` now builds nothing).
- **The upgrade is one transaction, and waits at most 5 seconds for any lock.** If it fails or gives
  up — a long-running reader, such as an activity export, holding a table it needs — nothing has
  changed, servers still on the previous version keep working, and you run it again. Every lock is
  held until it commits. Measured on Postgres 16 with 10 million activity events, 100,000 people
  and a million SSO identities, the whole upgrade took 6.7 seconds: sign-ins (which write `users`
  and `user_identities`) waited up to 4 seconds, and the activity log, changed last, was unreadable
  for 1.5 seconds at the end.
- **Keys are on for everyone.** To hold them back, switch **API keys** off under **Administration →
  Features → Authentication**; people can still see and revoke their keys while it is off.
- **Two optional settings:** `RATELIMIT_API_KEY` (1200 requests a minute per key) and
  `RATELIMIT_API_KEY_FAILURES_PER_IP` (120 lookups of unknown keys a minute per address).
- **Name your proxies.** Behind a proxy, `FORWARDED_ALLOW_IPS` must name exactly it: too narrow and
  a key limited to networks sees the proxy's address; as wide as the shipped Compose and
  Kubernetes settings (every private range) and a client inside them can claim any address.
- The control plane runs one more hourly sweep, for expiry reminders and to drop usage counts
  older than 90 days. Every API process writes its keys' usage counts every 30 seconds.

### Known limitations

- **No service accounts.** A key acts as the person who made it and stops when they leave. An
  integration that must outlive a person waits for service accounts, which this is built to take
  ([ADR-027](/docs/decisions#adr-027-personal-api-keys-scoped-per-resource)).
- **Data sources have no grants of their own.** A key's data access follows its owner's workspace
  roles, or reads a data source through a view its owner can open.
- **Keys can't call** administration, sharing, settings, the inbox, inspecting or importing a view
  file, data-source administration beyond signals and jobs, or creating a version-controlled graph.
  Use a password session for those.
- **Signing out everywhere, changing a password and End sessions leave keys working**, by design:
  revoke a key you no longer trust.
- The refresh audit (`refresh_events`) and graph commits record a key's owner, not the key.
- **Usage counts are best-effort.** A process that stops abruptly loses up to its last 30 seconds
  of counts, and a streamed response is counted when it starts.
- **Portal sign-ins can't make keys** unless an administrator turns on **Accept a fresh sign-in
  round trip for API keys**, and an Enterprise gateway that doesn't answer stops its users making
  keys until it does.
- **The inventory's counts take a moment on a large deployment.** A key's status depends on its
  owner's latest identity-provider sign-in, read for every owner: measured on Postgres 16, the
  counts take about 0.4 seconds at 100,000 keys from 30,000 owners with a million identities.

---

## [Unreleased] — Single sign-on first, with a way in when the identity provider is down

### Changed

**The sign-in page leads with single sign-on.** With a connection live, the first thing on the
page is **Continue with** the primary connection — the first in login-page order (**Priority**,
lowest first), marked **Primary** in Administration → SSO → Providers. Typing an email and pressing
Enter routes it: to the connection whose **Email domains** list its domain, otherwise to the
primary. Enter no longer trips the browser's "please fill in this field" on a password nobody
needed, and **Ask for an email first** no longer answers an unmapped domain with "We don't
recognise that email's domain". Passwords are the deliberate fallback: while **Passwords** is on,
**Can't use single sign-on? Sign in with email and password** opens a password step that carries
the email and works with password managers, and it is offered prominently whenever a single
sign-on attempt fails. Deployments with no connection keep the single email-and-password form.

**Turning Passwords off needs a ready break-glass account.** The switch is refused until an
active Super Admin with a password is marked as a system account — the door that survives an
identity-provider outage. Administrators without an SSO identity — Super Admins and org admins —
are no longer a hard refusal: the confirm lists them by name and role, each with **Make
break-glass**, and **Turn off anyway** proceeds. Both
checks run on the switch-off only, so saving another switch while passwords are off is never
blocked by them. The last ready break-glass account cannot be unmarked while passwords are off.

**A refused password sign-in looks like a wrong password.** While passwords are off, an account
that may not use one now gets `401 "Invalid email or password"`, after a password check that costs
the same, instead of `403 local_login_disabled` — so the form cannot be used to find out which
accounts are break-glass accounts or Super Admins. The activity log still records
`local_login_disabled`. Password sign-up keeps its 403.

### Added

**Automatic fallback when an identity provider goes down.** The control plane checks every OIDC,
SAML and Enterprise gateway connection each minute — the discovery document and signing keys, the
single sign-on URL, or the gateway URL through the back-channel allowlist — and confirms an outage
only for a connection it has seen working, after three minutes of failure on fresh evidence; it
ends after five minutes of health. While one lasts:

- the sign-in page says *We can't reach {connection} right now*;
- Super Admins with a password can sign in with it, through **Administrator sign-in**, so somebody
  can always get in to support everyone else — break-glass accounts always could;
- people already signed in through that connection keep working past their daily
  re-authentication, for up to a day more, instead of being sent to an IdP that cannot answer;
- through an Enterprise gateway, sessions keep their outage grace as before, and the ones that
  end land on the sign-in page with the notice instead of the gateway's own sign-in. The page's
  automatic gateway sign-in, and the app's in-place re-sign-in, skip a gateway that is down
  instead of waiting on it.

Browser reports never count, and when detection is not running nothing opens by itself.

**Emergency password access.** Administration → SSO → Settings opens password sign-in to everyone
for 1 to 24 hours, with a reason; it closes itself, and **Close now** ends it early. While it is
open, **Extend** keeps it open for up to 24 hours from now — as often as an outage needs, never
more than a day ahead, so somebody decides again at least daily; extended before it lapses,
nobody who signed in through it is sent back to a dead identity provider. Sessions opened
through it, or by a Super Admin during an outage, end at their first renewal once single sign-on
is back — usually a brief redirect that lands people where they were — and never last more than a
day. The same page shows **Single sign-on status** (what detection last saw, and when it is not
running), **Break-glass accounts** and their readiness, and the admins a switch-off would affect.

**One command when nobody can sign in.** `python -m backend.scripts.reset_admin_password --email …
--break-glass` sets a password, marks the account as break-glass, clears its failed sign-in count
and signs its old sessions out — then sign in at `/login?password=1`.

**Outages and fallback sign-ins in the activity log, said as what happened.** An outage
confirmed and over (`idp.outage.detected` / `resolved`); the emergency window opened, extended,
closed early or closed by itself at its deadline (`auth.config.password_fallback_opened` /
`_extended` / `_closed` / `_expired`), with who did it and the reason in the log's *why*; each
password sign-in made while passwords are off, by its door — *Signed in with a password through
emergency access*, *…while single sign-on was down (Super Admin)*, *…with a break-glass account's
password* (`via` on `user.logged_in`; the SSO activity tab shows it as the row's reason); each
session kept past its daily re-authentication because its IdP was down, once per session
(`user.sso_reauth_deferred`); each emergency session that ended, and why; and accounts made or
no longer break-glass, including from the command line.

**Settings changes say what changed.** `auth.config.updated` records which switch moved, before →
after (*Passwords turned off — break-glass accounts only*), not only the values after the save. A
connection edit (`idp.provider.updated`) names the settings that changed — names only, never
values — and, before → after, whether it was turned on or off, its linking policy, its rating, and
**Link Super Admin and break-glass accounts too**.

**How to get a connection to Verified, and how to trust your corporate CA.** Running Single
Sign-On → *Getting a connection to Verified* says what decides each connection's rating and walks
an unsigned Enterprise gateway to Verified step by step — including keeping the same subject so
people already linked are still recognised. Deployment → *Corporate TLS trust for SSO* covers
building and checking the PEM bundle, setting it on both services that need it for Compose,
Kubernetes and Helm, rotating it, and what the logs say when it cannot be loaded.

### Security

**An unverified connection can no longer claim a Super Admin's or break-glass account.** Its
claims — `email_verified` included — are whatever the sender wrote, yet under an auto-linking
policy (**Strict**, the default) a hand-written payload naming an existing account's email
linked to that account — the break-glass Super Admin among them — for anyone able to reach the
sign-in endpoint. A connection below verified now never links itself to a system (break-glass)
account or one holding `super_admin` (`unsafe_auto_link`, reason `unverified_connection`);
Super Admins link it from their own account page. Every other account still links — an org
admin's included, since `org_admin` has neither `system:admin` nor user management — new
accounts are still created, and people already linked still sign in, so an unsigned gateway
keeps working as before for everyone it was trusted for: the risk its card states (and can now
fold away once read). An operator who accepts the risk for Super Admins and break-glass accounts
as well turns on **Link Super Admin and break-glass accounts too** on the connection — offered
on any connection below Verified, Unverified or Asserted — and every existing account links as
before.

**Only a Super Admin changes who is in a group that grants Super Admin.** Org admins manage
groups, and a member inherits every binding its group holds, so an org admin could add themselves
— or anyone — to a group bound to `super_admin` and so make a Super Admin. Adding or removing
members of such a group, or deleting it, now needs `system:admin` (403
`group_grants_super_admin`); every other group is managed as before. It matters more now that an
org admin's account links through a connection below Verified.

### Fixed

- **Two first sign-ins for the same person at once** — tabs restored together, each running the
  automatic gateway sign-in, or a double submit — no longer fail with "Database is temporarily
  unavailable" (`duplicate key value violates unique constraint "uq_users_email"` in the log). The
  second reads again and signs in to the account the first created; a conflict that survives the
  re-read is refused as `account_conflict`, with a reference, like any sign-in that cannot complete.
- **`SSO_OUTBOUND_TLS_CA_CERTS` adds your corporate CAs to the public roots** instead of
  replacing them. A bundle holding only the corporate chain — the documented way to use it — used
  to make every public identity provider (Entra, Okta) fail TLS the moment it was set.
- **An Enterprise gateway whose exchange runs in the browser** no longer shows *No gateway_url
  configured; this provider cannot sign anyone in* on its card. That shape has no gateway URL by
  design: the health check now looks at the browser exchange URL and, when the connection verifies
  against one, whether its JWKS URL is an allowed destination.
- **An unverified connection's warning says why, and how to fix it.** Instead of the same sentence
  for every case, the card names the setting to blame — *Trust unsigned*, TLS verification off, an
  unsigned portal payload — and what to change, with **Open its settings** beside it.
- Starting a sign-in against an identity provider whose discovery or metadata cannot be fetched
  lands on the sign-in page with a reference (`idp_unreachable` in the activity log), instead of a
  bare `503` JSON body.
- Turning **Passwords** off showed only a toast when Super Admins had no SSO identity; the list
  of who now reaches the page.
- `POST /auth/resolve` answers whenever single sign-on is on, not only under **Ask for an email
  first**; misses still all look the same.
- The IdP health card no longer claims the signing keys were checked when only the discovery
  document was fetched.

### Upgrading

- **The sign-in page changes for every deployment with a live connection.** It leads with single
  sign-on; people who sign in with a password use the password link. Set **Priority** so the
  connection most people use is first.
- **Super Admins with a password can sign in during a confirmed outage even while passwords are
  off.** If that is not acceptable, remove their passwords and keep break-glass accounts only.
- **Clients that read `403 local_login_disabled` from `POST /auth/login`** now get the `401` a
  wrong password gets.
- **Passwords off without a break-glass account** stays off; the new check applies to the next
  switch-off. Check **Break-glass accounts** on the Settings page.
- **A Super Admin or break-glass account first signing in through an unverified connection**
  (an unsigned portal, a gateway trusting unsigned replies) is now asked to link it from their
  account page instead of being linked automatically. Everyone else, org admins included, links
  as before; a Verified connection links Super Admins automatically too. To keep the old
  behaviour on an unverified connection, turn on **Link Super Admin and break-glass accounts
  too** under its **Identity**. The same holds for an Asserted connection (a portal reading a
  proxy's header).
- **Set `SSO_OUTBOUND_TLS_CA_CERTS` on `aggregation-controlplane` as well as `viz-service`.**
  The outage prober runs there; without the bundle it can never reach a connection behind your
  corporate CA, so it never confirms that connection's outage. A bundle is read once per
  process: after replacing it at the same path, restart both. Deployment → *Corporate TLS trust
  for SSO* has Compose, Kubernetes and Helm steps.
- The migration `20261014_1000_sso_fallback` adds three nullable columns to `app_auth_config`
  and the `idp_provider_reachability` table.

### Known limitations

- Portal and dev connections, and gateways whose exchange runs in the browser, are not probed:
  cover their outages with the emergency window.
- Each Enterprise gateway in server mode receives one request a minute with no session handle;
  a 401 or 405 reads as healthy. The integration contract tells gateway teams.
- Anyone able to make the IdP unreachable from the server can open the password door for Super
  Admins, which is why only Super Admins get in automatically.
- A closed emergency window keeps working on other servers for up to 30 seconds.
- Deactivating or deleting the last break-glass account is not blocked; the Settings page flags
  it.

---

## [Unreleased] — Find views by how their data is kept, when they changed, and who changed them

### Added

**Versioned or External.** The **Versioning** menu in the Explorer's filter row narrows the list to
views whose data is versioned in {brand} (changed through drafts, review and publishing) or kept by
another system. Every card and list row says which it is, and so does the preview's *What this
view is built on*. A view with no data source of its own is judged by its workspace's default
source. The menu and labels follow the **Version control** switch: off, they are hidden.

**Date.** One menu filters on when a view was **Created** or last **Updated** — any change, to its
settings, its layout or its data. Pick a period (Today, Past 7 days, This month, Last quarter…),
type any number of past days, or choose a custom range on a two-month calendar. Days are the
reader's own calendar days, both ends included. The address keeps the period rather than the
dates, so a bookmarked *Past 7 days* means the past seven days whenever it is opened.

**People.** Replaces **Creator**: pick one or more people and say what they did — **Any**
(created it or edited it last), **Created**, **Edited** or **Published** (published the data
behind it last). You are always first in the list, and a bookmark of *views I edited* means the
same to whoever opens it. Old links filtered by creator still work.

**The workspace Views tab filters like the Explorer.** Search, Versioned/External, Date, People
and Source sit in its toolbar, with the same chips underneath. Its People list comes from the
server, so it names everyone, not just the people behind the first 50 views. **Browse in
Explorer** now opens the Explorer with the tab's filters.

**Every filter shows what it would leave.** Each option in the Versioning, Workspace, Source, Type,
Tag, Visibility and People menus shows how many views it would leave given your other filters; a
choice that would leave none is greyed out. The Source menu also marks each source Versioned or
External and names its workspace.

**No dead ends.** When nothing matches, the Explorer and the workspace Views tab list each active
filter with how many views removing just that one would bring back — click one to drop it — instead
of only offering to clear everything. **Clear all filters** now has an **Undo**.

**Counts in the Date menu.** Each period shows how many views it would show, and the calendar
marks the busy days with a dot.

**Who shaped a view.** Cards and list rows show the faces of whoever created a view, edited it last
and published its latest data, each person once; hover one for what they did and when, click it to
show only views by that person. The preview lists them as **Contributors**.

**Type filters into the search box.** `by:ada`, `is:versioned`, `updated:<7d`, `tag:pii`,
`created:2026-09` and the like turn into the same chips their menus make as soon as they are
finished, with suggestions and counts while you type; the rest of what you type stays a search. A
value that matches nothing, or more than one thing, is never guessed. **Backspace** in an empty box
removes the last chip, with an **Undo**. The workspace Views tab takes them too.

**Filter by anything (Shift+F).** One searchable list of every filter value in the Explorer — each
person, tag, source, workspace, type, date period and visibility — with live counts and a check by
those already on. **Ctrl/⌘+Enter** picks several in a row.

**Saved filters.** Save any set of filters (and the sort, if you chose one) under a name filled in
from what it does — *Versioned · Updated past 7 days · By Ada Lovelace* — and it becomes a pill beside
the Explorer's quick filters: one click puts it back, and the pill lights up whenever its filters
are on screen. Rename it, point it at the current filters, copy its link, reorder it or delete it
(with an **Undo**) from its **⋯** menu. Saved filters belong to your account, up to 30 each.

**Since your last visit.** Back after half an hour or more, the Explorer (beside the **All Views**
heading) and each workspace's Views tab say how many views are new or updated since you were last
there, counted with your filters; click a number to see exactly those. Their cards are marked **New since your visit** or **Updated
since your visit** until **Mark as seen**.

API: `GET /api/v1/views/` and `/views/stats` take `sourceKind`, `createdBefore`, `updatedAfter`,
`updatedBefore`, `contributorIn` and `contributorRole`; list items carry `sourceKind`;
`/views/facets` takes every list filter plus `fields`, counts each dimension with the OTHER filters
applied, and adds `contributors`, `workspaces`, `dataSources`, `visibilities` and `sourceKinds`;
`GET /views/count` returns how many views a filter set leaves; `GET /views/histogram` counts views
created or updated per hour (or ten minutes) over a window, with the same filters. Views carry
`createdByAvatarId`, `updatedByAvatarId` and `dataUpdatedByAvatarId`. `/views/saved-filters` lists,
creates, renames, reorders (`PUT /order`) and deletes the caller's own saved filters.

### Changed

- **A failed load says so.** The Explorer used to answer a server error with "No views match your
  search". It now shows the error, with **Try again** — and, when the Versioned/External filter
  can't be answered, a button that removes just that filter.
- **The preview's data-source line names version control.** It said *Managed graph* or *External
  graph* from how the source was first connected, which called many versioned sources external.
- **Clearing every filter keeps your sort and layout.**
- **Sort, Grid/List and density sit on the right of the All Views heading,** beside what they
  change, so the filter row above holds only filters.
- **The workspace Views tab counts the whole workspace.** Its summary counted only the first 50
  views the page loaded, so in a large workspace every number was short.
- An invalid `createdAfter` is now refused with a 422 instead of being compared as text.
- **A version store that goes down is asked again every 30 seconds, not on every request.** The
  versioned-sources lookup kept serving its last answer after a failed refresh but retried on the
  very next call, so with view lists now asking, each request would have waited on a connection.

### Removed

- **Featured Views.** The Explorer's banner of pinned views is gone. Nothing in the app pins a
  view, it looked only at the first page of results, and the same views were in **All Views**
  below it, where a pinned view still says **Pinned**.

### Fixed

- **`f` favourites the focused card with Caps Lock on**, now that **Shift+F** opens the filter list.
- **Recent and a created date now narrow the list together.** Recent's 7-day cutoff used to replace
  a narrower created date instead of combining with it.
- **The bar for selected views sits in the middle of the list.** It started at the middle of the
  window instead, so it hung to the right, further still beside the sidebar.
- **A person's hover card opens above them in the lower half of the screen,** instead of running
  off its foot.
- **A view's tags are the same wherever you look.** The view wizard opened every view with no tags,
  so tags added in the Explorer were missing there, and a tag added in the wizard replaced all of
  them; tags couldn't be cleared from the wizard, and a description changed there was never saved.
  The Explorer's and the workspace tab's preview, the view page, the canvas and the wizard each kept
  their own copy of a view, so a change made in one reached the others only after a reload. A save
  now refreshes them all, and the preview shows what it saved straight away. Emptying the
  description in the preview's **Edit details** now clears it.

### Upgrading

- One migration, `20261013_0116_saved_filters`, adds the `saved_view_filters` table. It only adds;
  run it with the usual `alembic upgrade head`.

### Known limitations

- **Edited** and **Published** match each view's latest change only: a view records who changed it
  last, not everyone who has.
- One role applies to everyone picked in **People**.
- A view with no data source of its own (it reads its workspace's default) is never stamped by a
  publish, so for it **Updated** sees only settings and layout edits, and **Published** never
  matches.
- While the version store can't be reached, views carry no Versioned/External label and that filter
  can't be applied; the rest of the Explorer works.
- Your last visit is remembered by each browser, not your account, so another computer counts from
  its own last visit.

---

## [Unreleased] — Who did what, where and why: one activity log, and analytics that see the data

### Added

**Administration → Activity: one log of what people do across the platform.** The RBAC-only Audit
Log page at `/admin/audit` is replaced by an explorer of every recorded change: sign-ins and access, aggregation
and freshness operations, data sources and providers, version control, group membership and
platform settings. Lenses (Operations, Access, Identity, Data, Content, Platform, Security), a date
range, and filters for a person — as the one who acted or the one it happened to — action, outcome,
whether a reason was given, and free text. An insight band compares the range with the period
before it: events, people active, operations started by hand, the share of changes that said why,
volume by kind, a weekday × hour punchcard (UTC), the most active people, the most hands-on data
sources and how often each is touched, the most frequent actions, and the reasons people give. The
timeline groups by day, folds repeats and offers newer events without moving the page; each event
opens a drawer with who, when, where and why, links to the run, source, group, view or workspace,
and the other events from the same request and on the same target. Every filtered view is a link,
and **Export** downloads it as CSV. Workspaces gain an **Activity** tab with the same explorer,
scoped to that workspace's operations, access and data changes, for its admins.

**Every manual operation names its person.** Aggregation runs record who started them and why
(`aggregation_jobs.triggered_by` and `stated_reason`), through the web tier and across the
control-plane proxy. Job History shows *Manual · by {name} — "why"* on each run and filters by who
started it. Recorded once each, as the person, with the request it came in: re-trigger, resume,
cancel, delete, purge, skip, limits, schedules and fleet settings; Freshness rebuilds, retries, bulk
and provider/fleet refreshes, reconcile runs and automation holds; data sources added (by hand
or from a view package), changed, removed, restored, made primary or switched projection mode;
providers registered, changed or deleted; version control enabled, retried, abandoned or
re-synced, and duplicate copies collapsed; discovery runs and asset statistics refreshes;
dead-lettered messages redriven or deleted, admission limits, graph-store query limits and graph
cache rebuilds; feature flags, the profiling policy and the node-identity default; and group
membership — by hand, or by the identity provider's sync, which now records the memberships it
actually changed.

**Asked, never required: why.** Wherever work is started, stopped or destroyed, the dialog asks
for an optional reason, with one-click suggestions for that kind of change and the person's own
recent reasons, and says who will be able to read it. One-click actions get a prompt that is also
their confirmation, so nothing asks twice. Safe resets, previews, limit tweaks and settings edits
do not ask.

**Activity is kept for two years.** `ACTIVITY_RETENTION_DAYS` (730 unless set; `0` keeps
everything; less than a year counts as a year, so the longest range stays whole) bounds both the
activity log and the outbox it is copied from. A daily sweep on the control plane deletes what
happened before that horizon, oldest first, a batch per short transaction, pacing itself so a first
run that clears years of history shares the database. It never deletes an outbox row the relay has
not copied, nor the password events sign-in reads back. The end of the timeline says how long the
log keeps activity, and a range whose previous period reaches past the horizon shows no change
rather than a comparison with what is left of it, and says why.

**The explorer from the keyboard, and what needs a look.** `j`/`k` (or the arrows) walk the
timeline and Enter opens an event; in an open event `j`/`k` or `←`/`→` step to the next and
previous, and Esc returns to the row you reached; `/` searches and `?` lists the keys. Above the
figures, *Needs attention* says what they suggest, each one click from the events it is about: a
source run by hand at least daily (a schedule could take it over), a source only one person ever
operates, manual operations up by half or more, and changes that mostly gave no reason. Each
hands-on source shows the faces of the people who keep operating it, and picking a person puts
them in focus: who they are, when they are busiest and what they do most.

**Zoom in from the chart, and search that helps.** Drag across *What happened, by kind* — or click
one day or week — and the whole explorer narrows to exactly those days, as a log console's
histogram does; *Back* retraces each zoom. Search is the widest field on the bar: focused, it
offers the searches made here before (kept in this browser) and words the range can answer — the
reasons people gave, the sources and targets acted on most — picked with ↑/↓ and Enter, and what
it matched is marked in each row. A range longer than search reads offers *Search the last 90
days* instead of a disabled box. Under it, a person is picked by face from the people active in
the range and then reads as their name; their part, the actions (several at once), the outcome and
whether a reason was given are pills, each saying what it is set to.

**Analytics → Data: what the platform holds, and how it got there.** Entities and relationships as
they stood at the end of each period — so a pruned graph shows as a fall — overall, by workspace
and by kind of source, with the sources that moved most; sources onboarded, under version control
or external, by provider type, and the wait for a first build; and version-control adoption by how
graphs are kept. When version control cannot be read, that section says so and the rest still
loads.

**Richer Analytics tabs.**
- *Engagement:* who is around (active this week, seen, gone quiet, never signed in) and when
  people use the platform, by weekday and hour.
- *Content:* distinct viewers over time, how far each view reaches, how many new views are read by
  someone other than their author and how soon, and views built against opened, by kind or by who
  can see them.
- *Health:* how ingestion is driven — runs started by hand against automatic and onboarding runs,
  the share started by hand, the run failure rate, and the most hands-on sources.
- *Workspaces:* a pulse of each workspace, period by period, so one that went quiet mid-range shows
  as a gap; and *By hand* and *Access* columns in the table.
- *Workspace drill-in:* what the workspace holds over time, and how its ingestion ran.

**API.** `/api/v1/admin/activity/*` (`system:audit:read`) and
`/api/v1/admin/workspaces/{ws_id}/activity/*` (that workspace's admins), each with `events`,
`events/newer`, `events/{event_id}`, `summary`, `catalogue` and `export.csv`;
`GET /api/v1/admin/analytics/data` and `/usage`; and `GET /api/v1/directory/people?ids=`, which
names up to 100 people for any signed-in reader. Mutating requests may carry an optional
`X-Activity-Reason` header. See `docs/RBAC.md` §Activity log.

### Changed

**`auth_audit_log` is the activity ledger.** Each record stays immutable; beside it sits a
rebuildable projection in indexed columns (category, audience, severity, outcome, actor, subject,
target, workspace, data source, stated reason, correlation id), so every filter runs in SQL.

**Administration's "Audit Log" is now "Activity"**, second in the System group, and holders of
`system:audit:read` (Org Auditors) can open Administration, landing on it.

**The public trigger endpoint accepts only `manual`, `onboarding` and `api`**, so a rebuild started
by a person cannot be recorded as automation.

The analytics document cache moves to schema version 3; documents rebuild on first read.

**A busy replica answers "try again shortly" instead of timing out.** Free-text activity searches,
exports and the first build of a summary each get a fixed share of a replica's read connections.
Past it, a request waits briefly, then gets `429` with `Retry-After` (`"code": "busy"`) rather
than taking the connections the readiness probe needs. Of several replicas missing the same
summary, one builds it and the others wait for its result. The warmer prepares every lens of the
activity explorer for the last 7, 30 and 90 days, not only the unfiltered view.

**A zoom adds up days already counted.** The activity insight band is the sum of whole days. Each day
that is over is counted once and kept, in Redis, until it has gone three days unread. Any range — a
preset, a zoom, or the period it is compared with — adds up the days it covers, so a zoom into days
already counted reads none of the log's rows. The warmer counts each lens's last 180 days before
anyone opens them, and the counts survive a restart. Days not yet counted are read a fortnight at a
time and kept as each fortnight lands, so a long range that cannot be counted within one request
is ready after a few, instead of timing out every time. How often each source is run by hand is
read from a new index that holds the operations (`idx_aal_cadence`), without touching the table.
Measured with 300 people reading the explorer on a ten-million-event log, about one action in
eight a zoom: a zoom's band answered in 96 ms (p95 204 ms). Before, it took 15 s (p95 24 s), and
one zoom in five was refused or timed out. The readiness probe stays at p95 63 ms (was 4.7 s), and
none of the 6,929 requests failed.

**People, times and values, drawn as what they are.** Wherever a record names a person — who
started a run, who changed a running job's limits, who acted in the activity log, who added a group
member or rebuilt a source — they appear with their face (profile picture, the illustration they
picked, or initials) and name, linking to them in User Management, with their email and id on
hover; an id that names nobody stays the id, and a deleted account is still named, and marked.
Times read by age ("12 min ago", "Today 09:41", "Mon 18:02", "12 Oct") and move together on one
shared clock; hovering gives the local time with its zone, UTC and ISO. Job History shows each
run's timeline — created, started, finished — with how long it waited for a worker and how long it
ran, counting up while it runs. In an activity event, a change reads as before → after (several at
once as one per field), every value is drawn by kind — durations and sizes in their units, yes/no,
statuses, links, ids named where the event names them — and the raw payload is a highlighted,
foldable tree that copies as JSON — as is an entity's or a relationship's raw data in its drawer.
`GET /api/v1/directory/people` and the activity API also say
which illustration a person picked (`avatarId`) and whether they have a profile picture
(`hasImage`), so a page of people without pictures asks for none.

**Theme colours take their opacity — an app-wide visual change.** About 1,700 classes asked for a
theme colour at an opacity (`bg-canvas-elevated/95`, `border-glass-border/50`, `text-ink-muted/60`)
and emitted no CSS, because the theme's variables hold whole colours: translucent panels and sticky
headers were see-through, and those borders fell back to the default grey, a bright line in the dark
theme. They now render. A surface takes its alpha; a glass border at an opacity is a divider in the
theme's own ink (subtle in the dark theme, as it always was in the light one); text never fades
below its token, so muted labels stay legible, and `/0` still hides. About 170 tints at in-between
amounts (`/8`, `/12`, `/98`) emitted nothing for a second reason — they are not on Tailwind's scale
— and render too. A source test now fails any such class.

**Redis waits a moment for a free connection.** With all of a role's pooled connections busy, a
command now waits up to `REDIS_<ROLE>_POOL_TIMEOUT` seconds (2) for one instead of failing at once,
which sent every caller of a burst to its fallback together: sign-in checks to the database, cached
graph reads to a rebuild. The cap on connections is unchanged; `0` fails at once, as before.

### Fixed

- The audit page filtered people and targets after the page limit, so a filtered page could come
  back short or empty. Administration → Activity filters in the query. `GET /api/v1/admin/audit`,
  kept as it was for API clients, still filters that way.
- Data sources added through the API recorded no creator; `created_by` is now set.
- In proxy mode — every deployed topology — manual aggregation runs recorded nobody.
- A request that ran out of time could answer `500` instead of `504`, when the deadline fell inside
  a middleware that turns a cancelled handler into "No response returned".
- **Zooming the activity chart crashed the page.** It fell over with "The page hit an unexpected
  error and stopped rendering" (`Cannot read properties of undefined (reading 'slice')`). The
  chart remembered the hovered day by its position, and the zoomed chart has fewer days, so the
  position named none. A chart now lets go of its hover and drag whenever its days change.
- **The activity event lists had no request deadline.** The timeout middleware took any path ending
  in `/events` for a live stream. Streams are now named one by one, so the lists answer `504` like
  any other read.
- **A slow activity export could be cut off mid-file and still look complete.** The 30-second
  deadline closed the download cleanly, so nothing showed it was short. The export now runs to the
  end, like the other streamed downloads: it is capped at 50,000 rows, and each process runs at
  most two at a time.
- **Analytics → Data said aggregation runs are kept for 90 days, whatever the setting.** It now
  reads `AGGREGATION_JOB_RETENTION_DAYS`, the setting the prune deletes by. Time to first build
  says how far back runs reach, or says nothing when every run is kept.

### Security

- A client `X-Request-ID` is honoured only when it matches `^[A-Za-z0-9._:-]{1,128}$`; otherwise the
  server makes one. It is now the correlation id that groups a request's events.
- The control plane trusts the forwarded `X-Activity-*` identity only behind its internal token,
  and re-validates each value. The web tier builds them from the session, never from the client.
- Recorded values are stripped of control, format and lone-surrogate characters, so a hostile
  payload cannot stop the relay.
- The workspace activity routes force the workspace scope on the server, and never return raw
  payloads.
- The CSV export neutralises spreadsheet formulas.

### Upgrading

- **Four migrations:** `20261010_1000_activity_ledger` (DDL on `auth_audit_log`, inspector-guarded,
  no data updates), `20261010_1100_job_provenance` (`aggregation_jobs.triggered_by` and
  `stated_reason`), `20261011_1000_activity_pulse` (a partial index on `auth_audit_log` for the
  workspace pulse) and `20261013_1000_activity_cadence` (a partial index over its manual
  operations: 3.4 s and 171 MB for 1.5 million operations among ten million events; the ledger
  takes no writes while it builds, and the relay waits). Run the upgrade job before rolling out.
- **The activity band's kept counts change shape.** The first band after the upgrade counts its
  days again; the warmer does this for the leading views.
- **`AGGREGATION_JOB_RETENTION_DAYS` is read by both roles now.** The control plane prunes
  finished runs to it, and the web tier says how far back runs reach. Compose, the Kustomize config
  maps and the Helm chart set it on both (90 unless set). If you set it, set it alike on both.
- **Copying the audit backlog** (see the entry below) also classifies each event for the activity
  log, newest first, at roughly 3,000–5,000 events a second — about ten minutes per two million
  events. Administration → Activity says *Importing earlier activity* until it finishes.
- **Event storage roughly doubles:** events are kept both in `outbox_events` and in the ledger, each
  for `ACTIVITY_RETENTION_DAYS`.
- **The first activity retention sweep** deletes ledger events and relayed outbox rows from before
  the horizon — two years unless set. Set `ACTIVITY_RETENTION_DAYS` alike on the control plane,
  which deletes, and the web tier, which tells readers how far back the log goes. The Helm chart
  and the Compose file take one value for both; the Kustomize base sets it in both config maps.
  Set `0` before upgrading to keep everything.
- Browser clients may send `X-Activity-Reason`; it is in the CORS allow-list.

### Known limitations

- The ledger is not partitioned, so retention deletes in batches rather than dropping a partition.
- Who started a run, and why, starts at this release; earlier manual runs show their trigger only.
- Entity history starts when daily profiling began, and aggregation runs are kept for
  `AGGREGATION_JOB_RETENTION_DAYS` (90 unless set), so the Data tab and runs by origin reach no
  further back than that.
- Client telemetry carries no workspace, so the workspace pulse counts view opens, view changes and
  recorded operations only. Punchcards are in UTC.
- A moved data source is attributed to its destination workspace only.
- Version publishes and merges stay in graph history (Reviews); the ledger covers version control's
  onboarding side.
- A stated reason is free text and may contain personal data. Auditors can read it, and so can the
  workspace's admins for a workspace change; the field says so.

---

## [Unreleased] — Exports you can follow from anywhere, and cancel

### Added

**Exports follow you around the app.** An export the server prepares, whether a data source's file
or a view with its data, no longer lives only in the dialog that started it. Close the dialog,
go back to the canvas, change page or reload, and an **Exports** panel at the bottom right keeps
showing it: the step it is on, what it has written, how long it has taken and, when it can tell, how
long is left. The file downloads by itself the moment it is ready, wherever you are, and the panel
says so before it does. With several tabs open, it downloads once. The panel minimises to a pill
showing the overall progress, and a finished export can be downloaded again until it is dismissed.

**Cancel an export.** An export started by mistake can be stopped from its dialog or the Exports
panel, which asks once more first. The person who started it can cancel it, and so can a
data-source manager (`POST …/versioning/graphs/{graphId}/exports/{jobId}/cancel`). A queued export
never starts. A running one stops within seconds, and the part of its file already written is
removed. One that finished just before the cancel reached the server is not downloaded by itself;
the panel offers it instead.

### Changed

**The export dialogs show progress the way the panel does.** Both use one component: a progress
ring with the percent done when the export's size is known, the steps (a spreadsheet's column pass
included), live counts of entities and relationships, the bytes written and the time taken, and
the note that the download starts automatically.

### Fixed

- **Closing an export dialog no longer leaves the file undownloaded.** The dialog stopped following
  the export when it closed, so the file downloaded only if the dialog was opened again.
- **A spreadsheet export reports progress while it reads its columns.** CSV, TSV and Excel read
  every record once for their columns before writing any. That first pass reported nothing, so the
  dialog sat at "Starting…" for half the export.

### Upgrading

- Nothing to run. Exports started before the upgrade don't record who started them, so only a
  data-source manager can cancel those.

### Known limitations

- A view package's export shows live counts and its steps, but no percentage: its total isn't
  counted up front.
- A hidden browser tab doesn't check on its exports. The download starts when the tab is shown
  again, or from another open tab of the app.

---

## [Unreleased] — View packages at 100k+ entities, new data sources from a package, and duplicate-safe version control

### Added

**Import a view package into a new data source.** The view wizard's import can now target *a new
data source* instead of an existing one. You pick the FalkorDB provider, a label and a graph name,
and the name is checked as you type. The semantic layer is matched for you: the package's own one
when it exists in this environment (a changed one is shown as drift), otherwise the best match by
entity and relationship types, the same scoring the Add data source wizard uses. You can also pick
another, *Create from this package* or *No semantic layer*. The package's data is written as the new
source's first version, keeping its entity ids, with no draft and nothing to publish. The
platform's rollup connections, when the package carries them, are rebuilt rather than copied, and
the check report says how many. Every view in the package is imported afterwards. Opening the same
package again follows the copy it made; *Make another copy* makes a further, independent one.
Needs `viewImportEnabled`, `versioningEnabled` and permission to manage data sources
(`POST /views/transfer/packages/{uploadId}/new-source`).

**Duplicate identifiers no longer fail "Enable version control".** Before copying anything, the job
now lists every urn that more than one node in the graph carries, and it pauses until a manager
decides. The page shows the counts (same type and across types), a sample and a full CSV, and warns
when other data sources read the same graph. *Collapse N duplicates and continue* keeps one copy
per urn (the latest `lastSyncedAt`, then the lowest internal id), moves the other copies' edges to
it and deletes those copies from the FalkorDB graph, then rebuilds the rollups. Nothing is deleted
until the decision, and *Give up* after it does not bring the copies back
(`GET /graph/bootstrap/duplicates[?format=csv]`, `POST /graph/bootstrap/decision`).

**An optional S3-compatible store for import and export files.** `OBJECT_STORE_BACKEND=s3` keeps
them in a bucket on Amazon S3, MinIO or Google Cloud Storage (through its HMAC interoperability
keys), with optional presigned URLs so browsers upload and download straight from the bucket.
It is off by default, and boto3 is only installed from `backend/requirements-s3.txt`.

**`python -m backend.scripts.bench_versioning`** generates a package or a FalkorDB graph of any
size and times export, inspect, import, publish, seeding a new source and enabling version control.

### Changed

**Large view packages import, and fast.** Importing 100k nodes and 100k edges took 7–12 minutes on
a worker, and inside a web server it was killed at 120 s. Two integrity checks grew with the square
of the graph; they are now linear and give the same answers. Measured at 100k + 100k: import into an
empty source 85 s, publish of the 200k changes about 28 s (it was 23 minutes at a tenth of that),
package export 15 s, a new source from the package 49 s, and enable version control with 1,000
duplicates pauses within 3 s and finishes 42 s after the decision.

**Exporting millions of entities takes minutes, not hours.** An export read the version store a
page at a time, and Postgres planned each page on its own. Without statistics for the partitioned
table it expected a few hundred entities, so for every page of 2,000 it sorted every version row
left: about 500 entities a second on a 2M-node graph, around seven hours for 7M items. Each part of
the graph is now read by one query, streamed, and the next page is read while the last is written.
On 2M nodes and 2M edges the whole package takes about three minutes, at full speed from the start.
An export's plan counts and a replace import's read of the graph stream the same way.

**Imports look entities up with one array, not thousands of parameters.** Each import window looked
up the entities its rows name with IN lists of up to 20,000 bind parameters, compiled one at a time
on the worker's event loop and planned again by Postgres for every length. They now go as one array:
a 100k + 100k import takes 62 s instead of 80 s, and 1M + 1M takes 592 s instead of 772 s.

**Version-control jobs run only on the versioning worker, and resume.** Imports, exports, publishes,
package checks, enabling version control and purges never run in a web server any more. The worker
runs them on three lanes, `projection`, `transfer` and `bootstrap` (`GRAPHVER_WORKER_LANES`), which
Helm, the Kubernetes base and compose now deploy. A job holds a lease: if its worker dies it is
taken over within about two minutes and resumes from its last committed window, and a worker that
was taken over cannot write any more. A job's status request no longer changes it. A failed job
says whether to resume it or start again.

**View package files move without copies.** A package is uploaded in resumable 16 MiB parts and
checked by a job (`POST /views/transfer/packages/uploads`, `PUT …/parts/{n}`, `POST …/complete`).
Its data is imported straight from the upload, which is kept while a job still needs it. Export is a
job that writes the zip once (`POST /views/transfer/packages` now returns 202 with the job).
`POST /views/transfer/packages/inspect` also returns 202. `/packages/{id}/data` answers 409
`not_inspected` before the check finishes and 410 `upload_expired` once the upload is gone.

**Drafts with 100k+ new entities open without loading them all.** The first read of a large draft
loaded every created entity's payload. It now reads them page by page.

### Upgrading

- Three graphver migrations (`20261008_1000` to `20261008_1200`). They also run from
  `create_schema_and_partitions` for a separate `GRAPHVER_DB_URL`.
- **Cut over in one release.** Apply the migrations, scale the old `versioning-worker` to 0 (on Helm,
  roll the web tier first, so nothing still runs jobs in-process), then start the three lanes. Jobs
  the old worker left running are taken over once they go silent; an import that had already staged
  rows fails with "Start it again". A deployment without the transfer lane queues imports, exports
  and publishes that never start; system status shows the backlog per lane.
- `GRAPHVER_TRANSFER_INPROCESS` is no longer read (a WARNING says so) and `JOB_STALE_AFTER_SECS` is
  gone. `IMPORT_COMMIT_WINDOW` now defaults to 10000. New, all optional: `GRAPHVER_BOOTSTRAP_SLOTS`,
  `GRAPHVER_BOOTSTRAP_PER_PROVIDER`, `GRAPHVER_JOBS_PER_WORKSPACE`, `GRAPHVER_DRAIN_SECS`,
  `GRAPHVER_JOB_WEDGE_SECS`, `GRAPHVER_PACKAGE_SEED_WINDOW`, `GRAPHVER_PACKAGE_PROJECT_WINDOW`,
  `GRAPHVER_BOOTSTRAP_BACKFILL_MAX_WRITES`, `GRAPHVER_BOOTSTRAP_BACKFILL_PAUSE_MS` and the
  temporary `GRAPHVER_NARROW_SQUASH` kill switch. See `docs/versioning/08-import-export.md`.
- With `OBJECT_STORE_S3_PRESIGN=1`, add the bucket's origin to the site's `connect-src`
  (`CSP_CONNECT_SRC` or `frontend.cspConnectSrc`) and a CORS rule to the bucket.

### Known limitations

- Publishing holds the whole draft in worker memory: about 420 MB for 200k changes and 3.2 GB for
  2M, which took 3.6 minutes under the graph's lock, with one 8.5 s stall of the worker's event
  loop. A draft of several million changes needs a worker sized for it.
- A worker's event loop can stall for 120–170 ms (p99) during the heaviest windows. Leases are kept
  alive by a separate thread, so jobs are not lost, and the web servers run no jobs.
- Exports still write package format 1. This release reads both 1 and 2; the next one writes 2.
- Giving up a new data source while its data is being written into FalkorDB can leave the new graph
  behind.

---

## [Unreleased] — A guide and docs for every reader, checked against the product

### Added

**Six new User Guide pages.** *Requesting Access* explains each "you can't do that" message and
which way of asking works; *Editing in a Draft* and *The Review Center* cover changing data and
publishing it; *Feature Switches* describes all 28 switches by the names Administration → Features
shows; *Data Freshness & Ingestion* covers keeping lineage current; *Analytics* explains who sees
what. Administration → Features' **Learn more** opens the new page — it used to open one that
didn't exist.

**Help shows the guide pages for the screen you're on.** The Help panel opens with **For this
page** on every signed-in screen, above the quick start.

**Three new ways into the docs.** The docs hub has cards for Integrators (a new *API Guide*),
Security Reviewers (a new *Security Overview*) and Data Engineers (a new *Onboarding a Data
Source*), alongside New Engineers, Architects and Operators. New pages: *Contributing*, *Testing &
CI*, *Kubernetes*, *Observability*, *Runbooks* and a *Configuration Reference* generated from every
environment variable the backend reads. Pages that existed but weren't in the reader now are:
*Property Storage*, *Database Domain Ownership*, *Feature Switch Lifecycle*, *Top-Level Nodes
Performance*, the *Back-channel SSO Contract*, the *Production Cluster Overlay* and the
2026-09-10 upgrade note.

**Reading paths that keep your place.** Each persona's pages — in the docs and in the guide — are
a path you can follow: the page shows the step you're on, its end offers the next page, the sidebar
ticks off what you've read, and the hub picks up where you left off. Progress stays in your
browser.

**The docs and the guide work on a phone.** The table of contents opens as a drawer, search fills
the screen, and "On this page" folds into the top of the article.

### Changed

**Search finds the part of a page that answers.** *Search everything* (⌘K / Ctrl+K, or "/")
searches every section of every page and every FAQ answer, matches a word in any form, forgives a
typo and ignores filler words. Results are grouped by page with the sections that matched, the best
page first whichever reader it is in, and choosing one opens the page at that section. *Filter
pages* in the sidebar uses the same index, and both hubs' search boxes open *Search everything*.

**The User Guide teaches the product as it ships.** The pages people start with described an
Explorer that was an open canvas, a "Save as View" button, renamed visibility tiers, a five-step
wizard and favourites in the sidebar. Every page was checked against the code and rewritten where
it had drifted; each task page now says what to have ready, what you should see after each step,
what to do if you don't, and where to go next. The guide's "Before you start", "If …" and
"Admins" notes render as callouts.

**The engineering entry points match the code.** *Developer Setup* follows the real `dev.sh`, a
seed command that works and the first sign-in's password change; *Backend* is a router map;
*Architecture*, *Frontend* and *Data Architecture* drop the mock provider, the Web-Worker layout
and the session in local storage; *RBAC* and *Feature Flags API* list every permission and switch;
the ADRs record what superseded what.

### Fixed

- A link to a section of a page opened the top of the page, and a new page opened as far down as
  the previous one had been scrolled.
- *Filter pages* matched only titles and descriptions — and only the exact phrase — so most
  searches found nothing; on the hubs, "share a view" found nothing at all.
- "On this page" links for headings that contain the product name went nowhere.
- Code blocks' **Copy** buttons were invisible on touch screens.
- Wizard help links opened the guide in the same tab, unmounting the wizard and throwing away what
  you had entered. They open a new tab.
- Four deep links into the docs pointed at headings that don't exist.
- Guide reading times were typed by hand and had drifted; they are computed from each page.
- Identity-provider health — reachability and certificate expiry — on the SSO admin pages was
  empty in every container deployment. Every API process checks it now.

Guards keep this from drifting again: every link the app shows into the guide or docs must open a
page, every guide page must end by pointing the reader on, every seeded switch, permission and role
must be documented, every signed-in page must offer help, and the configuration reference must
match the code.

### Security

- **A password someone else chose has to be replaced.** The first administrator chooses its own
  password at its first sign-in, whatever `ADMIN_PASSWORD` it was created with; before, only three
  published values asked for that. The same holds for a password an administrator sets for someone
  else, when creating the account or with **Reset password**. While the change is pending, the
  server refuses every request except the change itself, on every route, from a session signed in
  with that password. Signing in through SSO is unaffected: someone who signs in through the
  identity provider and also has a local password keeps working, and can replace the password on
  **Account settings**.
- **Sign-in events reach the audit table in every deployment.** The relay that copies them into
  the append-only `auth_audit_log` — with the refresh-token and product-event retention sweeps and
  the analytics warmer — never ran in Docker Compose, Kubernetes or Helm. The control plane runs
  them now, one copy at a time. The activity log also shows changes to the SSO back-channel host
  list, and **Recent activity** on Account settings shows password resets, reset links, role
  changes and suspensions done to your account.

### Upgrading

- **The first administrator may be asked for a new password.** At the first start after upgrading,
  a system account still signing in with its starting password (`ADMIN_PASSWORD`), or with one
  published in this repository, must choose a new one at its next sign-in. Scripts that sign in
  as it need the new password afterwards. An administrator who already chose its own password —
  on **Account settings**, with a reset link, **Reset password** on its own row, or the host's
  reset script — isn't asked again, even if `ADMIN_PASSWORD` has since been set to it, unless it
  is one of the published ones.
- **The product-event retention sweep runs for the first time.** It deletes product events —
  views opened, traces and searches, which Analytics counts — older than
  `PRODUCT_EVENT_RETENTION_DAYS`, 400 days unless you set it. Raise it before upgrading if you
  want to keep more.
- **The control plane copies the audit backlog.** On an install where the relay never ran, its
  first pass copies every event since installation into `auth_audit_log`, continuously until it
  has caught up.

### Known limitations

- **Request access** on the Access denied card can't load its list of roles for most accounts, so
  the request isn't sent; and **Add member** on a workspace's Members tab works fully only for
  Super Admins. *Requesting Access* and *Workspace Admin* describe the routes that work today.
- Two screens still have a placeholder rather than a screenshot: a semantic layer's **Health** tab, and
  Administration → **Infrastructure** on the Observability page.

---

## [Unreleased] — Docs that stay inside the deployment, and a debt register that matches the code

### Changed

**The in-app docs no longer send readers to GitHub.** Wherever a doc linked to one the reader did
not carry, the link was an absolute URL into the public repository, which on a deployment that cannot
reach it led nowhere. Those links are relative now, and the pages they pointed at — versioning
chapters 02–05 and 07–11, the versioning suite guide and glossary, and the draft-lineage notes — are
in the reader under **Versioning**. A relative link with an `#anchor`, or one that climbs out of its
folder (`../DATA_ARCHITECTURE.md`), now opens in the reader too; both used to open a new tab on a page
that did not exist. The docs tests check links with the reader's own resolver, and fail if a doc, a
guide or an FAQ answer links anywhere on GitHub again.

**Nothing else points at public GitHub either.** The landing site's GitHub buttons — in the
navigation, the open-source call to action and the footer — open the docs at `/docs`, the way its
other links already route into the app. `SECURITY.md` describes private vulnerability reporting
without a URL and links the known-issues list in the repository. The Helm chart no longer names a
home page, the FAQ no longer sends readers to GitHub, and the ingress-nginx chart repository and the
FalkorDB module download in the deploy notes are variables you point at a source your cluster can
reach.

**The technical-debt register, the roadmap and the status pages were re-verified against the code.**
`docs/TECHNICAL_DEBT.md` was last checked on 2026-08-25 and had drifted: four of its items had
closed, four had changed shape, and eleven risks were missing. `PLAN.md`, the overview's roadmap and
maturity sections, the canvas book of work, the scaling plan (the three-tier split it called
deferred is deployed), and the versioning chapters' status and roadmap sections now say what the
code does. `SPEC.md` is marked as the historical design it is.

### Known limitations

- **No shipped deployment config sets `ENV=production`**, so the production-only safeguards — the
  15-minute token cap, shared replay caches, credential encryption, the control-plane token, and
  readiness on shared revocation — only log a warning. Set it yourself until the configs do
  (`docs/TECHNICAL_DEBT.md` §1.1).
- **The zero-config quickstart does not boot.** The README and `QUICKSTART.md` now say so (§2.1).
- **The kustomize manifests apply no schema migrations**; run the upgrade by hand before rolling out
  a release that carries one (§1.5).
- Repository files outside the in-app reader, such as `QUICKSTART.md` and `loadtest/README.md`, are
  named rather than linked from the docs it carries.

---

## [Unreleased] — One placement rule for every view surface (preview)

### Added

**One placement contract, behind the `placementContractEnabled` flag (off by default).** Which layer
of a view an entity is in used to be decided separately by the server compute, the canvas, the
wizard, Layer Studio, the trace overlay, search badges, Build Mode and import, and they disagreed:
entities jumped columns when the server answer arrived, the wizard preview contradicted the canvas,
and property and condition rules placed nothing. With the flag on, all of those surfaces use one
contract — a Python reference and a TypeScript twin held equal by a shared corpus of 140+ cases in
required CI. Rules are the AND of their criteria and finally work for tags, URN globs,
`propertyMatch` and conditions; the first layer wins a tie; types match whatever their case; a child
whose own type a layer claims is shown in that layer with the *Placed* path tag, while hand
placements still carry their subtree. Creating a view, or saving its layers, with a new or changed
rule that can never match is refused with a message naming it (`PUT /views/{id}`, which the wizard
uses to save a view's details, does not check rules). See `docs/services/ASSIGNMENTS.md`.

**`python -m backend.scripts.placement_dry_run`** reports, per saved view, what turning the flag on
would change and why, before anyone sees it.

**Orphaned entities, for power users.** An orphan is an entity whose type the ontology says sits
inside another (a Table inside a Schema) but which has no parent in the data. Most people just want
to see the data, so nothing changes on the board, in the default lists or in the status chips.
Power users find orphans in two places:

- In the wizard's and Layer Studio's entity browser, the **⋯ More filters** button after *Unassigned
  only* has an **Advanced** section with **Orphans only**. It lists every orphan, with the server's
  exact count (or "many" when the count could not finish in time), and they stay assignable like any
  other entity.
- On the Context View canvas, the **Display** menu has an **Advanced** section with **Orphaned
  entities…**. It opens a side panel with each orphan's name, type and layer in this view, a
  **Reveal** button, and **Place in layer** on a draft.

`GET /graph/nodes/top-level` takes `orphansOnly=true` (see `docs/TOP_LEVEL_NODES_PERFORMANCE.md`).
Orphans work the same with `placementContractEnabled` on or off.

### Fixed

- **The entity browser's total.** Its "N top-level · M orphan" line counted only the last page
  loaded. It now shows the true total ("N total").
- **Paging the stored top-level list.** On large data sources, paging skipped same-named entities at
  a page boundary. It now pages by name and URN like the live query, and old cursors still work.
- **Moves in a draft.** An existing entity given a new parent in a draft was not listed under that
  parent until the draft was published, and a top-level one stayed at the top level. It is now
  listed under its new parent.
- **Totals from version history.** Reads served from version history (just after a merge, or as-of)
  reported a too-low top-level total when they had not scanned everything. They now report none, so
  there the browser may show no total and its coverage bar counts only loaded rows until the count
  is known, as it already does when the live count times out.

### Upgrading

- Nothing changes until an admin turns the flag on. Before that, run the dry run and follow the
  runbook in `docs/services/ASSIGNMENTS.md`. Turning the flag off again rewrites no view.

### Known limitations

- With the flag on, the canvas, trace and search still read containment as source = parent, so
  `BELONGS_TO` children can be placed differently there than on the server.
- Export, scoped replace, the search Layer filter, open-view type feeds and column totals keep
  today's rules until server-side membership (the next phase).
- The browser cannot tell a whole-number float from an integer, so a text rule on a whole-number
  float from 1e15 up to 2^53, or a rule value stored as an integer of 2^53 or more, can place an
  entity differently on the canvas than on the server.
- Reads served from version history (just after a merge, or as-of) still page the top-level list by
  name, so same-named entities at a page boundary can be skipped there.
- On those reads, *Orphans only* can be slow on very large graphs: it scans every containable
  entity.
- In a draft that deletes top-level entities that are not orphans, the orphan total is low by that
  number.
- A top-level entity given a parent in a draft (an orphan being fixed, for example) moves under that
  parent, but top-level totals, the default list's included, still count it until the draft is
  published.
- An entity moved from one parent to another in a draft is still listed under its old parent too
  until the draft is published.
- An entity orphaned only inside a draft (its parent link removed there) is not listed until the
  draft is published.

---

## [Unreleased] — Every page scrolls

### Fixed

**The sign-in page, and every page like it, scrolls when the window is shorter than the page.**
On a window shorter than the sign-in card, the single sign-on buttons and everything under the
form (*Forgot your password?*, *Sign up*, *Documentation*, the version line) were out of reach,
and nothing showed there was more. The app shell never let the document scroll and clipped
whatever a page drew below the window. The same happened on sign-up, both password-reset pages,
the invitation page, the dev and portal sign-in pages, and the forced password change, where the
submit button is the only way forward. These pages now scroll, and a page opened from a scrolled
one starts at its top.

**Signed-in pages that clipped instead of scrolling.** The Review Center had no scroll area at
all, and the Administration menu ran off the bottom of a 1080p screen with no way to reach Single
Sign-On, Audit Log or its footer. On short windows, landscape phones and at 200% zoom, Ingestion
(including its Jobs tab), Analytics and Semantic Layers squeezed their content to nothing under
their pinned headers. They now keep at least 10rem for it and scroll the whole page when the
header does not leave that. The access-denied and feature-off panels, the 404 page, the error
screens and the access-revoked notice now scroll instead of cutting off their top or bottom.

**On phones, the app fits the visible screen.** The shell used `100vh`, which on a phone is the
height with the browser's toolbar hidden, so the bottom of every page sat behind the toolbar. It
now uses the dynamic viewport height where the browser supports it.

### Known limitations

- Dialogs and drawers were not part of this sweep. A few with no height cap (the docs search, the
  permissions dialog, the sign-in account-collision notice) can still run off a very short window.
- On narrow screens (a phone held upright, or a small laptop at 200% zoom), the main navigation
  stays expanded and takes most of the width. Pages with their own side rail (Administration,
  Semantic Layers) then push content off the right edge, Ingestion → Freshness wraps its sticky
  filter bar over the table, and on a phone the top bar's search box wraps over the page.
  Collapsing the navigation fixes this. It is a width problem, which this change does not
  address.
- The list in Admin → Features sets its maximum height from the window, not from the space left
  under the banners, so while a banner shows its last row can sit below the fold.

## [Unreleased] — Branding that saves, combined traces, and time for very large graphs

### Added

**Select several entities and trace them together.** On the Context View canvas, ⌘/Ctrl-click
adds an entity to the selection and Shift-click adds a range (also across columns); Space or
⌘/Ctrl+Enter toggles the focused row. Every selected entity's incoming and outgoing lineage lights
up at once, their upstream and downstream partners stay at full strength instead of dimming, and
the selection bar counts how many entities feed the selection and how many it feeds. **Trace N
entities** (or `T`) traces them as one picture: every selected entity is an origin, each partner is
measured from its nearest origin, and the dock says "Tracing N entities" and lists them, each with
a remove button that narrows the picture without fetching again. Up to 25 entities are traced at
once. `F` opens the Lens on the whole selection.

**A guide to scaling for hundreds to thousands of users** (`docs/SCALING_CONCURRENT_USERS.md`,
in-app under Operations). It starts from the real ceiling (FalkorDB query threads on the shard that
holds a data source) and works through every tier: replicas and workers per service, a Postgres
connection worksheet for the per-process pools against `max_connections`, FalkorDB and Redis
sizing, the timeout ladder, metrics and alert thresholds, a load-test procedure, and ready-to-apply
profiles for ~100, ~500 and ~1000+ concurrent users.

**Guides for Advanced Search and Display Rules, a developer reference, and examples.** Two user
guides (in-app under Viewer and Builder), `docs/features/search-and-rules-reference.md` (every
predicate, operator and endpoint, the library pack format, curl and Python recipes) and
`docs/examples/search-and-rules/` (ready-made queries and two library packs).
`backend/scripts/publish_view_library.py` publishes a library pack to one view, or to every view of
a data source (a dry run unless `--apply`), and `backend/common/schema/view-library.v1.json` is a
JSON Schema for the pack format. The Advanced Search **Library** menu can now export the view's
library and import one.

### Changed

- **Loads and searches on very large graphs get the time they need.** Per-query budgets that cut
  10-60 s queries off are raised: canvas reads 15→30 s, nodes 20→45 s, top-level 30→60 s,
  edges-between 40→80 s, aggregated reads 30→60 s per step, an Advanced Search unit 15→45 s and its
  request 40→100 s, the default soft deadline 30→60 s. The API's graph and trace tiers go 60→120 s
  (aggregation 45→90 s), and the browser waits up to 150 s. Each layer still outlasts the one inside
  it, and every per-query budget stays under the production cluster's `TIMEOUT_MAX` of 120 s. Env
  overrides still apply.
- **A failed search no longer counts as a graph outage.** Three in a row used to open the circuit
  breaker for every graph read on that data source for 30 s; it is now answered as a
  `SEARCH_FAILED` rejection. Hydrating a page of hits after a long scan gets 5 s instead of 0.5 s.
- **The Branding page keeps what you type.** A save that loses a race opens a panel listing the
  fields both sides changed, with **Keep my changes** or **Discard mine**, instead of asking you to
  reload and type it again. A refresh in the background never overwrites a form you are editing,
  and a save sends only the fields you changed, so the rest keep following the `APP_BRAND_*`
  defaults. The description now reaches the page's meta description and the sign-in screen, and
  the support email shows as **Contact support** in the Help panel.
- **Helm:** Postgres `max_connections` (400) and Redis `maxmemory` / `maxmemory-policy` (2gb,
  `volatile-lru`, with the pod's memory raised to fit) are values, matching compose and the k8s
  manifests, instead of the server's 100 connections and 256mb `noeviction`.

### Fixed

- **Branding could not be saved.** On every database built by the installer or the baseline
  migration the branding row was never seeded, so each save answered "Someone else updated branding
  while you were editing" and nothing was stored. The first save now creates the row. The SSO
  settings page had the same fault and the same fix.
- **Tracing a multi-selection showed only the first entity**; the others and their lineage were
  dropped from the picture.
- **The production anti-affinity patch matched no pods**, so replicas could all land on one node.
- **`kustomize build` panicked on the production and production-cluster overlays.** Each
  `$patch: delete` is now its own patch; all four overlays build.

### Upgrading

**Full detail:** `docs/RELEASE_NOTES_2026-09-30_branding-traces-timeouts-scaling.md` — what was
wrong behind each report, every value that moved and every knob that tunes it, rollout order,
verification, and how to go back.

No migration. The new timeouts are defaults: a deployment that pins `HTTP_TIMEOUT_*`,
`FALKORDB_*_TIMEOUT` or `DEEP_SEARCH_CHUNK_TIMEOUT_MS` keeps its own values. `VITE_TIMEOUT_*` are
baked in at build time, so rebuild the frontend image. A load balancer or gateway in front of the
app with an idle timeout under 150 s (60 s is a common default) cuts the longest requests off
before the app can answer: raise it.

### Known limitations

- **Searches and display rules are shared per view.** There is no data-source-level library;
  publishing a pack to a data source means importing it into each of its views, which the publish
  script does.
- **Scripts sign in with a session cookie.** There are no API tokens or service accounts.
- **A share link carries one entity**, so Share is not offered for a combined trace.
- **Slow queries now hold a graph slot, a FalkorDB thread and a database connection longer** before
  they give up; see the scaling guide's trade-offs.

---

## [Unreleased] — SSO sessions that still work the next day

### Fixed

**After signing in with SSO, every graph could say "Taking a little longer than usual" and never
load.** Signing out and back in with a password fixed it; for gateway users, signing in with SSO again
did not. Four causes, each fixed where it starts:

- **The page did not know which cookie held its CSRF token after an SSO sign-in on the page.** With
  `AUTH_ENVIRONMENT_ID` set, the CSRF and expiry cookies carry the environment in their name
  (`nx_csrf_production`), and the page learned it only from `GET /auth/me` on load or from a password
  sign-in. The Enterprise Gateway's button and automatic sign-in, a portal sign-in, an invited signup
  and the gateway's silent re-sign-in all started a session without it — so every write went out
  without its CSRF token and was refused, graph reads included (they are POSTs), the CSRF repair could
  not help, and renewal ahead of expiry was off. Every response that starts, renews or repairs a
  session already named the environment in its body; the page now takes it from each, and the CSRF
  repair (`GET /auth/csrf`) names it too, so a repair can always finish itself. This is also the
  "CSRF token missing or invalid" that came and went.
- **A gateway session could start already past the daily re-authentication limit.** The limit counts
  from when the identity provider says the person signed in, and a gateway reports the corporate
  portal's original login (`lastLogin`) — days old for many people. The session was refused at its
  first renewal, minutes after sign-in, every time. No session now starts past the limit: OIDC and SAML
  ask the identity provider for a fresh sign-in once (`prompt=login`, `ForceAuthn`); gateway, portal
  and custom connections, which have no way to ask, and an identity provider that ignores the request,
  count the limit from that sign-in. `user.logged_in` records `auth_time_anchored`.
- **Loading permissions could renew the session by a route of its own**, missing the handling of the
  re-authentication answer, so a session that could have been renewed silently ended at the sign-in
  page instead. It now goes through the same renewal as everything else.
- **The canvas showed a session problem as a slow graph**, retrying forever. A sign-in the page could
  not repair now reads "Reconnecting your session", with a Reload button, and keeps retrying.

**Coming back the next day ended an SSO session at the sign-in page.** An SSO session past the idle
(12 h) or absolute (7 d) limit now goes back through its identity provider — silently for a gateway,
and without forcing a password prompt for OIDC or SAML — instead of a dead end. Password sessions are
unchanged.

**A busy moment could sign gateway users out.** The gateway's silent re-sign-in treated a 429, a 5xx
or a dropped connection as a refusal, which a 9am rush behind one corporate address produces. It now
retries once; if the corporate side really says no, the sign-in page opens with the reason.

**Signing out did not stick for gateway and portal users.** The automatic sign-in waited only a
minute, in that tab only, so a new tab signed the person straight back in. It now waits, in every tab,
until someone signs in.

**A gateway whose sign-in runs in the browser could not sign anyone in behind the shipped frontend
image.** The page's Content-Security-Policy allows only its own origin (`connect-src 'self'`), so the
browser refused the sign-in trigger and the browser-side translate call before they were sent — the
button, the automatic sign-in and the silent re-sign-in all failed, and nothing reached either
server's logs. The frontend container now takes the gateway's origins in `CSP_CONNECT_SRC`, and a
call the policy blocks says exactly that, naming the origin to add. The connection form names it too.

**A failed renewal could land on "You're already signed in".** A refused renewal cleared no cookies —
the framework drops a response's headers when the route raises — so the sign-in page found the
still-valid access cookie and, since `GET /auth/me` did not consult revocations, reported a live
session. A refused renewal now clears the session cookies, and `/auth/me` and `/auth/csrf` refuse a
revoked session, so the page shows why sign-in is needed instead.

**Re-authenticating now keeps your place.** A session that ends mid-task — renewal refused, or
signed out by the server — returns to the page and query it was on after signing in again, through
the identity provider or on the sign-in page, instead of the home page.

**More gateway renewals finish without anyone noticing:**

- **A gateway with no browser half renews in place.** Its corporate cookie rides every request, so
  renewal now redeems it with one call instead of navigating the page away and back.
- **Re-authentication goes back to the session's own connection**, not to whichever connection the
  person used most recently.
- **A gateway token stamped a few seconds in the future is accepted.** Its issue and not-before
  times now get the same clock-skew allowance (`JWT_CLOCK_SKEW_LEEWAY_SECONDS`) as everything else.
- **A failure that was only the network is retried.** The browser's own call to the corporate host
  timing out, answering 429 or 5xx, or not answering at all (a VPN still connecting) is retried once
  and is not held against the next attempt; the sign-in page also tries again once its one-minute
  hold lapses and when the network comes back.
- **A slow gateway cannot outlast the renewal.** The renewal re-check gives up after 10 seconds and
  counts that as an outage (the connection's grace applies); a connection's per-call timeout is
  capped at 30 seconds; the browser gives up on a renewal after 20, inside the server's 30-second
  rotation grace, so its retry is never mistaken for a replayed token; and name lookups for the
  gateway no longer hold up other requests while they wait.

**A session found dead by the background renewal left the tab signed in**, on a page whose every
request would fail, until something else noticed. The renewal now signs the tab out itself, as a
failed request does.

**When the gateway was down, the sign-in page gave no reason.** A renewal that failed only because
the corporate side did not answer now lands on the sign-in page saying so, and that the page will
try again — which it does, at once and after a minute — instead of a bare form.

**Gateway sign-in in the browser, with several tabs and on a laptop:**

- **A silent re-sign-in gives up after 45 seconds.** It holds every tab's requests while it runs,
  and a corporate host that never answered could hold them for over two minutes.
- **Every tab shows why sign-in is needed**, and none re-runs the call to the corporate host while
  a refusal is being honoured. Only the tab that tried used to know.
- **Renewal cannot call the gateway every two seconds.** It renews at half the token's life when
  that is under two minutes, and schedules by the server's clock rather than the laptop's, so a
  short token or a clock running fast no longer renews on a loop — each renewal being a call to
  the corporate gateway. It also catches up after a laptop wakes or the network comes back.
- **A gateway that reads the corporate cookie on the server signs people in automatically too**,
  like the other kinds, instead of waiting for the button.
- **SSO diagnostics blamed passwords for gateway failures.** A refused gateway sign-in — the button,
  the automatic attempt on the sign-in page, the silent re-sign-in — and a refused portal sign-in were
  written only to the server log. What reached the audit log was what the person tried next: typing
  their corporate password into the password form, recorded as `invalid_credentials` against an
  account that has no password to type. Those refusals are now recorded with their reference, reason
  and underlying error, and the password attempt says `no_local_password`.
- **The "Failed sign-ins (24h)" tile counted every warning in the log**, sign-outs and configuration
  changes included. It now counts failed sign-in attempts.
- **A revoked session kept working on some routes until its token expired.** Signing out, a password
  change or reset, and a role change are refused on the next request by routes that authenticate
  through the user — but the view, graph and view-version routes authorise on the token's claims
  alone and never checked, so a signed-out or demoted session kept its old access there for up to
  one access-token lifetime. Every route now refuses a revoked session.
- **Unlinking an SSO identity ended none of the sessions it had started**, including an admin's
  unlink of an identity believed compromised. It now ends the sessions that identity minted; the
  person's other sessions carry on.

### Added

**Sign-in problems, in Admin → SSO → Diagnostics.** Everyone who could not sign in over the last
day, week or month, one row per person with the people still failing first: why (the reason code in
words, and what to do), how often, whether they have signed in since, the connections their account
can use and whether it has a password, why their session ended before it, and each attempt's network
address, browser, reference and underlying error. Failures that happened before anyone could be named
— no corporate session on the request, a gateway that could not be reached — are shown beside the
person whose attempt followed from the same browser. Filter by reason or connection, or find a person;
built on the server from a bounded read (`GET /api/v1/admin/sso/failures`, `system:audit:read`).

**An Activity tab in Admin → SSO.** Every sign-in, failure, session ending, sign-out, identity link
and SSO configuration change as a table: when, person, connection, outcome, reason and the error
behind it, reference, and network address and browser, each its own column. Outcome chips carry their
counts; filter by connection and window; one search finds a person, an email, a reference or an
address; click a person or a connection to narrow to them; open a row for the whole record. Every
filter runs on the server (`GET /api/v1/admin/sso/activity`), so pages are full and paging continues
where it left off. Diagnostics keeps the problem list and the person lookup, and its *Given a
reference?* card opens Activity with the reference searched.

**End one person's sessions, in Admin → Users**, without suspending them — a lost laptop, a session
you do not trust. They are signed out everywhere and can sign straight back in
(`POST /api/v1/admin/users/{id}/sessions/revoke`, recorded as `user.sessions_ended_by_admin`).

**When each person last used the platform, in Admin → Users.** A sortable **Last seen** column, and an
**Activity** block in the user drawer: Joined, Last signed in (any kind of sign-in), Last seen (had
the app open) and Last activity (what Activity analytics counts). Last seen and last activity are
recorded to five minutes, one conditional row update per person per window.

### Changed

- **A daily-limit expiry ends only that session.** The user's other browsers carry their own limits;
  ending them all made every expiry on one device force a renewal on every other. An enterprise
  identity provider withdrawing a session still ends all of them.
- **A gateway reply with no sign-in time is never refused.** The *Require an authentication time*
  setting is retired: one renamed field on the corporate side locked out everyone on the connection.
  The daily limit counts from each sign-in instead, and the gateway still governs the session.
- **`user.sso_session_expired` carries a `reason`** — `reauth_ceiling`, `idle` or `absolute`.
- **A failed sign-in says who, why and from where.** `user.sso_login_failed` adds `email`, `user_id`
  and `external_id` when the attempt got far enough to know, the error behind the reason in its own
  `detail` field, and `client_ip`, `user_agent` and `path`. The reason itself is a code again:
  `bad_flow_cookie`, `token_or_idtoken`, `saml_validate`, `envelope_invalid`, `payload_rejected` and
  `idp_error` no longer carry the error text after a `:` or `=`.
- **`user.login_failed` says which refusal it was** — `user_not_found`, `no_local_password`,
  `account_inactive` (with `status`), `invalid_credentials`, `throttled`, `local_login_disabled` —
  with `user_id` and where the attempt came from. The person is told the same thing as before.
- **A renewal refused for a reason nothing recorded is recorded**: `user.session_refused` with
  `reuse_detected`, `no_record`, `family_revoked`, `user_inactive`, `sessions_revoked`,
  `session_idle` or `session_expired`.
- **A refused gateway sign-in shows the person a reference** to quote, as the redirect sign-ins do.

### Upgrading

- **A gateway connection with a sign-in trigger or a browser-side translate call needs its origins in
  the frontend container's `CSP_CONNECT_SRC`** (space-separated `https://` origins, e.g.
  `CSP_CONNECT_SRC="https://sso.corp.example"`): `env` in the k8s frontend Deployment,
  `services.frontend.cspConnectSrc` in Helm, the environment in docker-compose. Unset, the policy is
  exactly as before. A value that is not a bare `https://` or `wss://` origin stops the container from
  starting.
- A gateway connection's per-call timeout above 30 seconds is used as 30.
- A migration adds `users.last_login_at`, `last_seen_at` and `last_active_at`, and backfills
  `last_login_at` from each person's identity sign-ins. Password-only accounts fill in at their next
  sign-in; the other two as people use the platform.
- `require_auth_time` on existing gateway connections is ignored from now on; nothing to do.
- A migration indexes `outbox_events` on `(event_type, created_at)`. The build holds a write lock on
  that table for its duration — seconds on most installs; on a very large audit trail, run the
  upgrade in a quiet window.
- Audit rows for failed sign-ins now hold the network address and browser of the attempt. They are
  readable only with `system:audit:read`, like the rest of the audit log.
- **The server refuses to start with an SSO session limit that ends every SSO session**:
  `SSO_SESSION_MAX_AGE_HOURS` at or under one access token (`JWT_EXPIRY_MINUTES`). Unlike the idle and
  absolute limits, `0` does not switch it off. The shipped value is 24.
- **In production, the server refuses to start with `SESSION_ABSOLUTE_MAX_HOURS` longer than the
  refresh-token lifetime** (`JWT_REFRESH_EXPIRY_DAYS` × 24), a limit that could never fire; elsewhere
  it logs a warning. The shipped values (168 and 7) are equal and start normally.
- Size `RATELIMIT_LOGIN_PER_IP` for your largest corporate egress address: the gateway's sign-in and
  silent re-sign-in share that bucket.

### Known limitations

- A 403 for a missing permission still shows on the canvas as slow.
- Disabling or deleting a connection stops new sign-ins through it but ends no existing session;
  use the connection's **End sessions**. A disabled back-channel connection also stops re-checking
  its sessions with the gateway, so they run to their time limits.
- A role or workspace-access change ends the access token only; the session renews with the new
  access, by design. There is no receiver for an identity provider's own logout notifications
  (OIDC back-channel logout); an IdP sign-out reaches us at the next re-check or time limit.
- The Helm chart's `expiryMinutes` default is 60; the other deploy configs use 15. Against 60-minute
  tokens, a gateway connection's default 15-minute outage grace ends sessions at the first renewal
  that finds the gateway down: set it to at least twice the token lifetime.
- Tabs left open across the upgrade run the previous page until they are reloaded.

---

## [Unreleased] — Exports up to 50 GB, with downloads that resume

### Added

**Exports of up to 50 GB, prepared on the server, with downloads that resume.** The Export dialog no
longer streams a data source with version control from the web server while it downloads. The
versioning workers write the file, the dialog shows its place in the queue and then how far it has
got, and the browser downloads it once it's ready, with its size known. A download that breaks off
picks up where it stopped: the download answers `Range` and `If-Range`, which is what a browser's
Resume and `curl -C -` send. Close the dialog while the file is being prepared and it opens on that
export again; the file is kept for a day. A data source without version control still streams its
live graph as before.

**Clicking a relationship opens its details, the way clicking an entity does.** A line on the canvas
opens the relationship drawer. It shows the relationship's type and what it means, the two entities
it joins, its confidence, its properties, and who created and last changed it and when, with its
full revision history. Either end is one click away, on the same Back and Forward trail as the
entity drawer, so a walk can go from an entity to a relationship and on to the next entity. In a
draft, a lineage relationship's properties can be edited (staged with the rest of the canvas's
changes and saved in Review & Save) and the relationship deleted. A line that stands for several
relationships (a bundle, or one rolled up from children) opens as a connection that lists them at
the entities they really join, and each opens on the same trail. Combined flows, hierarchy links and
relationships on the published graph are read-only, and say why.

### Changed

- **The relationship drawer tells relationships from roll-ups.** Opening a line lists its
  relationships first, and says why the line joins those two cards when its relationships are
  between entities inside them. Roll-ups (the summaries the aggregation job computes, read-only) are
  listed apart, with what they are. When a line holds both, "All · Relationships · Roll-ups" narrows
  the list to either, with counts. The canvas draws what it did before. Hovering a line says whether
  it is a roll-up or how many relationships it stands for.
- **A roll-up lists the relationships it stands for.** Open a roll-up line (REPORTING → Executive
  Board Dashboard, "Stands for 14 flows") and the drawer lists the real relationships between
  everything inside the two cards, at any depth, by name — each opens like any other, and can be
  changed in a draft. They are read from the data source (a draft sees its own), up to 1,000;
  when there may be more it says so. New: `POST /graph/edges/beneath` (`{sourceUrn, targetUrn}` →
  `{edges, total, truncated}`).
- **The selected entity's partners scrolled out of a column are named, with which way they
  flow.** The tray at the column's edge now reads "Off-screen above" or "Off-screen below", and
  each entry names the entity the line really reaches, not the card it lands on: "order_key —
  feeds order_count · in GOLD › fact_orders". A line that stands for several entities reads "3
  consumers · in SILVER". A click opens the card down to the partner, scrolls to it and pulses
  it; the selection stays. Lines to the tray or its pill are drawn like any other line, with
  their arrowheads and motion, and leave the row on the side Marker sides says. × and Esc fold
  the tray into its pill whether trays are on or off. A selection scrolled away shows as
  "order_count (selected)", and a click goes back to it. The Display switch is now "Off-screen
  partners". While the relationship drawer is open on a line, its two end cards are lit and tagged
  **From** and **To** as the drawer names them (**Two-way** for a line both ways); nothing else
  dims, and the tags go when the drawer closes. An end scrolled out of view keeps the line drawn,
  docked to that end's entry on the rail, which carries its tag too.
- **One export can be 50 GB** (`GRAPH_EXPORT_MAX_BYTES`, was 20 GiB).
- **A running export says how far it has got.** Its job's `summary` holds the records read or written
  so far, the passes (a spreadsheet reads everything once for its columns, then writes it), and the
  bytes, until the finished summary replaces it; a finished one says whether its file is still
  `kept`. `POST …/exports` takes a `filename` for the download.
- **A stored export downloads uncompressed**, so that the browser knows its size and can resume it.
- **A click on a line opens the relationship drawer instead of the Edge Explorer.** The Explorer is
  one click away from the drawer. Its cards gain an "Open details" button, and their pencil opens the
  drawer in Edit.
- **Entities and relationships are edited in a draft only.** On the published graph the entity
  drawer and the Edge Explorer offer no edit controls; the drawer offers "Edit in a draft" instead,
  and on a data source without version control its Edit tab is disabled and says why. The drawer's
  JSON tab is read-only. A staged edit says it still needs Review & Save, with the way there.
- **A save answers with what it stored.** `POST /graph/changes` returns `entities`: each entity the
  save touched as a reader returns it now, with its `version` (`entitiesTruncated` past 500), and the
  canvas takes it — so editing the same field again is not a conflict with your own last save.
- **An entity's summary and its history, bounded.** New `GET …/entities/{id}/summary` says who
  created the entity and who last changed it on the line you are reading (in a draft: main at the
  draft's branch point, then the draft's own edits), how many revisions each line has, whether main
  changed it after the draft began, and — `include=value` — its value and token. `…/history` now
  pages newest first (`limit`, `before`/`nextBefore`, `scope=all|draft|published`, `branchId`), reads
  only main and the draft you name (403 for a draft you cannot read), and says what each revision
  changed, property by property. The drawers use these instead of downloading every revision.
- **The entity and relationship drawers share one frame, and keep their keys to themselves.** Keys
  typed in a drawer no longer reach the canvas: Backspace in a drawer does not delete the selected
  entity, and the canvas's letter shortcuts do not fire. Esc leaves a field first, then closes the
  drawer; ⌘S (Ctrl+S) stages an edit. When the drawer changes to another entity while you are working
  in it, focus moves to the new title. When it closes, focus goes back to where it came from. An edit
  in progress shows a stage bar, with Cancel and "Stage changes", on every tab. "Updated" names who
  made the change.
- **Both drawers end on the same two cards: Updated and Synced.** The cards fill the footer row
  (Synced no longer floats in the middle of it). Updated says when, and who (with their avatar), and
  marks a draft's own change. Its tooltip has the exact time, when and by whom the entity was
  created, and its revision counts. A change made on the published graph after your draft began is
  called out above the cards. The relationship drawer's Provenance section is gone; the cards and
  their tooltips say the same. Its Details say what the relationship means (in plain words, even
  when its type has no description of its own) and name each end and its type first, with the
  identifiers as a detail you can copy. An entity that isn't loaded on the canvas (the real end of a
  relationship inside a collapsed card) is named by the data source, not shown as its id.
- **The drawers stay fast on large canvases.** They read their own entity rather than the whole
  graph, so a pan, a pulse or a page of children arriving elsewhere no longer re-renders them. The
  list of places to move an entity is built only when you open it, and is searchable. Reading the
  relationships between a few known entities binds both ends in FalkorDB, so a relationship on a hub
  no longer walks every edge the hub has.
- **An update removes a property only when told to.** `POST /graph/changes`, the draft
  `…/changes` (stage) route and `PATCH /edges/{id}` take `unsetProperties: [name, …]` beside the
  payload. `properties` in an update merges key by key everywhere, including the stage route, which
  used to replace the whole bag. Naming a property both in `properties` and in `unsetProperties`, or
  `unsetProperties` on anything but an update, is a 422 (`invalid_patch`).

### Fixed

- **Some of a selected entity's lines could not be clicked.** A line to a partner scrolled out of
  the same column runs to its "Off-screen" tray entry or "↓ N connected" pill. It was drawn but
  took no clicks, and on the pill it ran diagonally across the rows. It now opens the relationship
  drawer like any other line, and it runs down the column's gutter to the pill instead of crossing
  the rows. In "On Hover" density, a hovered entity's lines vanished as soon as the
  pointer left the entity to reach one. They now stay while the pointer crosses over, and for as
  long as it rests on a line.
- **The line you clicked disappeared while you read about it.** In the default "On Hover" density a
  line is drawn only for the selected entity, and clicking the line took the selection, so the line
  vanished as its drawer opened. Now the line a drawer is open on stays drawn, whatever the density,
  and glows, and the board scrolls just enough to keep both ends clear of the drawer. Nothing else
  dims: every other line and card stays in view. The Graph canvas shows it as selected. The card
  that appears when you hover over a line names both ends and their types (it could show ids) and
  gives each relationship type its readable name.
- **An unstaged edit in a drawer could be lost without a word.** Esc, starting a trace, opening the
  Hierarchy Builder or following a lineage row closed or swapped the drawer and dropped the edit, and
  a canvas click selected the other entity while the drawer still showed the first. Now anything
  that would move the drawer waits, selection included, and asks: stage the edit and go on, discard
  it, or keep editing. Leaving the page asks too.
- **A stored export's download could be cut short.** It was held to the API's two-minute deadline,
  which ends a response cleanly, so a large file (a view package's, say) could arrive incomplete while
  looking whole, and nginx buffered it to disk. It now runs as long as it takes, as the streamed
  export does.
- **Anyone who could read a workspace could download its export jobs.** Listing a graph's exports,
  reading one and downloading it checked only workspace access, so another user's export of their
  private draft, or of a view you can't read, was yours to download. Each now checks again what
  creating the export checked: an export you may not read is a 404, and missing from the list.
- The download of an export whose file was swept now says so (404) instead of failing once started.
- **Editing an edge's properties in the Edge Explorer crashed** before anything was staged, and
  would have saved the canvas's own fields (`version`, `label`) as if they were properties. Edge
  properties are now edited in the relationship drawer and saved as the properties the edit changed,
  added or removed — so removing a property now removes it.
- **History for an entity or relationship whose id holds a `/` returned 404.** The versioning routes
  now keep an encoded `/` inside the id, as the graph routes already did — which covers a
  relationship id made from two URNs with paths.
- **Deleting an entity's property never persisted.** The save said "Saved" and the property came
  back on reload: the drawer sent the whole property bag, and an update keeps every property it
  doesn't mention. An edit now saves only what changed, and names each removed property. Around it,
  every other write path removes a property the same way: two edits of one entity in one save no
  longer lose the first one's removal; the stage-and-commit path no longer wipes the properties an
  edit doesn't mention; a new entity never stores the removal marker; and `PATCH /edges/{id}` no longer
  replaces a relationship's whole property bag with the few it names.
- **Edits made on the published graph were dropped while Save reported success.** Save there now
  keeps them, says they need a draft, and offers to open one.
- **An entity's schema fields and business label were never saved.** Both are now stored as the
  entity's properties, where the drawer reads them from.
- **A rename and an edit of the same entity were two changes**, and discarding one put the other's
  stale copy back on the canvas. They are one change now.
- **Saving the same entity twice conflicted with yourself.** The canvas kept each entity as first
  read, token included, so the second save merged against a value the draft had moved past.
- **A conflicting save failed with "Main has moved".** The conflict now names each field someone else
  changed, with the value it had, theirs and yours; Review & Save lets you keep yours or take theirs,
  field by field, and saves only what you changed on top of their version. A 409 `merge_conflict`
  from `/graph/changes` carries `current` (each conflicting entity as it is now) and each conflict's
  `entity_kind`.
- **In a draft, an entity's "Updated" could be a change the draft doesn't have** — the newest edit on
  any branch, including main after the draft began. It is now the last change on the draft's own
  line, and a note says when main has changed it since.
- **The Hierarchy Builder lost a new entity's description** — it was filed among the properties,
  where the save strips the name as reserved. It is saved as the entity's description.
- **A removed property named like one of the platform's own (`id`, `weight`, `confidence`, …) stayed
  on the live graph** — still shown, still matching search filters. The projection now removes any
  property except the node's own reserved fields and its identity property.

### Upgrading

No migration. To clear properties the projection left behind on the live graph before this release,
run `python backend/scripts/heal_native_leftovers.py` (a dry run, which lists what it would remove)
and then with `--apply`; it removes only a property the entity's published version no longer has.
A client that removed a property through the stage route by leaving it out of `properties` must now
name it in `unsetProperties`. The pod nginx's streamed-export location now also covers `…/exports/{job}/download`
(no buffering, an hour between reads): an nginx config of your own in front of the API needs the
same. Exports are kept in the object store for a day: keep it on a mount
(`OBJECT_STORE_BACKEND=local`) rather than in the database for exports of many gigabytes.

### Known limitations

- **Preparing a 50 GB export takes hours.** One export runs on one worker, at about 10 MB a second as
  NDJSON and 3.5 as CSV, which reads everything twice. Nothing splits an export across workers yet,
  or cancels one being prepared: "Export something else" leaves it to finish, and its file is swept.
- **A download longer than the load balancer allows one response is cut** (an hour, on the GKE
  manifests), and has to be resumed: the browser's Resume, or `curl -C -`.
- **Exports aren't compressed**, on the server or on the way: a 50 GB CSV is 50 GB to download.
- **A change on the main line names whoever published it**, not whoever made it in their draft.
- **Only a relationship's properties are edited**; its confidence and type are shown, not changed.
- **A line summarising a trace, or a combined flow drawn between two containers, lists no
  relationships** — it says what it stands for. Expand either end to see them.

---

## [Unreleased] — Imports up to 10 GB

### Added

**Imports of up to 10 GB, uploaded in parts that resume.** A CSV, TSV or NDJSON file can now be
10 GB (a JSON or Excel file, which is read whole, stays at 100 MB). The Import dialog sends the file
in 16 MB parts, three at a time, retries a part that failed, and shows how much is up. If the upload
stops (a dropped connection, a closed tab), choosing the same file again sends only what the server
doesn't hold yet. A file too large for its format is refused before any of it is sent. Scripts can
use the same routes (`…/imports/uploads`), or still send a file of up to 100 MB as one request.

### Changed

**Imports use a fraction of the memory, and run three to four times faster.** The importer held the
data source's whole graph in memory (about 4.4 KB per entity) and every row of the file. It now
works a window of 50,000 rows at a time, looking up only what the window names: 200,000 rows into a
200,000-node graph peaked at 490 MB instead of 1.4 GB, and memory no longer grows with the graph.
Rows, resolutions and entity versions are written in bulk rather than one statement each: that
import took 2 to 3 minutes instead of 8½. Every commit writes its entity heads in bulk too, so
large publishes, merges and reverts gain as well.

### Fixed

**An import's staged rows are cleared.** Every row of every import stayed in the database forever:
the retention setting was never used. The versioning worker now deletes the rows of imports finished
more than `IMPORT_STAGING_GC_DAYS` (7) ago.

### Upgrading

One migration, `20260927_1000_import_indexes`: an index on `node_versions (graph_id,
qualified_name)` and one on `import_rows (job_id, matched_entity_id)`. It builds them with a plain
`CREATE INDEX`, which holds writes to the table until it is done: on a large installation, run it in
a quiet hour. New settings, both optional: `IMPORT_MAX_BYTES` (10 GiB) and
`IMPORT_WHOLE_FILE_MAX_BYTES` (100 MB). The parts are kept in the object store: for multi-GB files,
keep that on a mount (`OBJECT_STORE_BACKEND=local`) rather than in the database.

### Known limitations

- **A 10 GB import takes hours.** It writes about 1,500 to 2,500 rows a second, and a 10 GB NDJSON
  file holds around 40 million rows. It runs on the worker, not in the web servers. The dialog shows
  the upload's progress and the job's place in the queue, but not yet the import's own progress.
- **An interrupted import starts over**, and an upload has a day to finish before its parts are
  swept.
- **A large import's staged rows take about the file's size again in Postgres** until they are swept.

---

## [Unreleased] — Imports and exports off the web servers

### Changed

**Imports and exports run on the versioning worker, not the web servers.** An import or export job
ran inside the web server that took the request, sharing its CPU and memory with every other
request. The web server now only queues the job, in Postgres, and the versioning worker runs it:
two at a time per worker process (`GRAPHVER_TRANSFER_SLOTS`), oldest first, each job taken by one
worker only. A job waiting its turn says so, with how many are ahead of it, in the canvas's Import
dialog, a view package's export and a view package's data import. The compose and Kubernetes
manifests run this way (`GRAPHVER_TRANSFER_INPROCESS=0`). Without a versioning worker (a single
process, the Helm chart), jobs run in the web server as before.

**Import and export files can live on a mount.** `OBJECT_STORE_BACKEND=local` keeps them as files
under `IMPORT_STORE_ROOT`, and that can now be any directory every server mounts: a shared volume,
or an S3 or GCS bucket through its FUSE driver (Mountpoint for Amazon S3, Cloud Storage FUSE). That
keeps multi-GB files out of the database. A file is written once, front to back, and a write that
fails now deletes what it wrote instead of leaving half a file.

### Upgrading

Nothing to migrate. The compose and Kubernetes manifests set `GRAPHVER_TRANSFER_INPROCESS=0` on the
web tier, so imports and exports start only while their versioning worker runs. On stop the worker
gives running jobs 40 s to finish, within its 60 s grace (compose now sets `stop_grace_period`).
New settings, all optional: `GRAPHVER_TRANSFER_INPROCESS` (on unless set), `GRAPHVER_TRANSFER_SLOTS`
(2 per worker process; an export job also takes one of its pod's `GRAPH_EXPORT_CONCURRENCY` turns,
so raise the two together), `GRAPHVER_TRANSFER_POLL_SECS` (1) and
`GRAPHVER_TRANSFER_QUEUE_TIMEOUT_SECS` (6 hours; a job no worker starts in that time reads as
failed).

To keep import and export files on a mount, set `OBJECT_STORE_BACKEND=local` and `IMPORT_STORE_ROOT`
to its path on the web servers and the versioning worker alike. Mountpoint for Amazon S3 needs
`--allow-delete` and `--allow-overwrite`. Files already in the database store aren't moved, so jobs
in flight when you switch need starting again.

### Known limitations

- **An interrupted job starts over.** A worker that stops mid-job (a deploy, a crash) takes the job
  with it: the job reads as failed, and running it again redoes it from the start.

---

## [Unreleased] — Views that travel between environments, and remember their versions

### Added

**A view can move to another environment.** Export any view, or any version of it, to a
`.view.json` file, and import it wherever the same data source is onboarded: the View wizard has a
new **Import a view** journey, the Explorer and each workspace's Views manager have **Import view**,
and a file dropped anywhere on the Explorer opens it. The import suggests where the view belongs,
measured on a sample of its own entities ("49 of 50 found here"), then looks up every entity the
view places and shows the match percentage. Anything not found is kept and marked, and goes live
if the entity appears later; you can also drop it, remap it to another entity, or map a missing
type to one that exists. Then the usual wizard steps let you change anything before it writes.
On the canvas, a chip counts the placements not found here and lists them with their layers.

**Importing a view that is already here updates it.** Each view carries an identity that crosses
environments and the hashes of its whole history. So a newer file of the same view becomes its next
version, and the import says how the two stand: the file is newer, the view here has moved on, or
both changed. **Replace** takes the file's design; **Merge** keeps what changed here, and the file
wins where both changed the same thing. A file can also create a new view, import as a separate
copy, or overwrite another view you can edit (its design is saved as a version first).

**Round trips lose nothing, and prove it.** The server writes a view's design (everything but its
ids, owners and label) in one canonical form and hashes it. The file carries that hash, and the
import re-reads what it stored and says whether it is exactly what was sent. When this environment
had to change something, such as custom node order where node sorting is off, the import says what
and why. Export, import, export and import again gives byte-identical designs. Name, description,
icon and tags travel beside the design, so renaming never breaks the view's identity, and settings
this release doesn't know are carried through untouched.

**Views have versions.** Every view keeps numbered, immutable versions of its design: v1, v2, …
Saving in the wizard, importing, restoring, a draft going live and exporting unsaved changes each
keep one, and **Save version** keeps one with a note. The view header's **Versions** opens the
history: compare any two versions (or one with the current design), restore one (the current
design is saved first, and sharing is left alone), or export it. An imported version shows how
much of its file matched. Canvas autosaves show as "unsaved changes since vN" rather than a
version each. A view that predates this gets its first version the first time it is needed.
Anyone who can read a view can export it; someone who can't edit it exports its latest version
as it stands, and nothing is written for them.

**A file of several views imports in one go.** Export several views from the Explorer's (or Views
manager's) selection bar. On import, map each source to a data source, check every view at once,
and review them in one table: create, update, copy, overwrite a view picked here, or skip; name;
visibility. A type missing where the views land is mapped once for every view from that source.
Each view then imports as its own request under one batch, so one failure doesn't stop the rest,
and **Retry failed** is safe to press.

**An import can wait in a draft.** On a data source under version control, a new view or an update
can go into a draft and go live when the draft is published or its review request merges. This is
the default where you can open drafts. Until then a new view is private and appears in no list,
count or search. The draft's Changes tab, its review request and the publish dialog show its
views, and a draft that changes only views can now be published. **Submit for review** is offered
as soon as the import finishes; a file's views each wait in their own draft, and are submitted
together, one review each.

**A view can travel with its data.** **View + data** in the export dialog packages the view with
its data source's own export (the view's entities or the whole source, published or from your
draft) as a `.view-package.zip`. Importing one brings the data into a new draft of the target
(adding and updating only, never deleting), checks the view against that draft so the entities the
data brought count as found, and puts the view in the same draft, so the two go live together.
If the data import fails, **Try again** runs it again into the same draft.

**Wherever a view is, so are these actions.** The view header has **Versions** and **Export**. A
view's card menu in the Explorer has **Export…**, **Versions** and **Update from file…**. The
canvas's **Import / Export** menu has a new **This view** section: export the view, export it with
its data, or update it from a file.

**All of this is a preview, off until an admin turns it on**: Admin → Features → **View versions,
import and export** (`viewPortabilityEnabled`). While it is off, none of the actions above appear
and the server refuses their requests. Versions are recorded all the same, so turning it on shows
each view's whole history. Two more switches, **Export views** (`viewExportEnabled`) and **Import
views** (`viewImportEnabled`), are on by default and decide which directions are allowed once the
preview is on. Exporting a view with its data also needs **Export graph data**; importing one needs
version control.

The formats, rules and API are in `docs/features/view-portability.md`. The file format's JSON
Schema is `docs/features/view-bundle.v1.schema.json`, rendered from the importer's own model.

**Graph data exports stream, at any size.** The export dialog first asks what the export will
hold, then the browser downloads the file while the server writes it: the first byte arrives at
once and nothing is built or stored first. The server reads the graph a page at a time from one
pinned commit, so memory stays flat whatever the size, and any pod can serve the download. A
3-million-node, 3-million-edge graph exported as 4.5 GB of NDJSON in under six minutes, with the
server at about 200 MB throughout. An export keeps about one CPU core busy while it runs, so each
server (a pod, across all of its worker processes) streams two at a time
(`GRAPH_EXPORT_CONCURRENCY`). Another waits for a turn, for up to 15 minutes, then gets 429 with
`Retry-After`; an export job waits its turn the same way. An export that would hold nothing says
why instead of downloading an empty file, and one too large for Excel's 1,048,575 rows per sheet
offers CSV before anything downloads.

**A data source without version control can be exported**, in View mode as in Edit mode: a cold
copy of its live graph, in any of the five formats. Its rows carry URNs, so importing it into a
data source with version control matches them there. The same is true while version control is
still being set up for a data source.

### Fixed

**Some exports downloaded empty files.** A view-scoped export only matched a view's placements by
URN, so a view on a version-controlled source (whose placements can be keyed `gv:<entity id>`)
exported nothing. The export job also ran inside its request, which the 120-second timeout ended,
and wrote to disk local to one pod, so its download could come from a pod that didn't have it.
Exports now stream (above), match every placement key the canvas writes, and never download an
empty file.

**Every format re-imports what it exported.** A list property written to CSV, TSV or Excel came
back as the text `['a', 'b']`; it is now written as JSON and read back as the list. A CSV cell
holding a line break (a description, say) split its row in two. A JSON array was taken for NDJSON
when its first line was valid JSON on its own. Parsing a large NDJSON or JSON file took time that
grew with the square of its size; it is now linear. Exporting then importing each format into the
same data source now reports every row unchanged.

**Import and export jobs outlive their request, and never read "running" once stopped.** They ran
as the request's background tasks, which the request's timeout cancelled after 120 seconds, and a
cancelled job read "running" forever. They now run as tasks of their own, a running job reports
in every 15 seconds, and one silent for 15 minutes (`JOB_STALE_AFTER_SECS`) — its server restarted —
reads as failed: "The job stopped before it finished … Start it again."

**Import and export files are kept where every server can read them.** Uploads and export artifacts
were written to disk local to one pod, so a download or an import could land on a pod that didn't
have the file. They now live in the database, in 1 MB chunks, swept after a day
(`OBJECT_STORE_TTL_HOURS`). A download whose file was already swept is a 404, not a broken file.

**Large uploads reach their routes.** The 100 MB body cap for uploads only matched paths no upload
route used, so a bulk import, a view package, or a view file over 8 MB was refused at 8 MB. Those
routes, and checking and importing a view file's designs, now take up to 100 MB; everything else
keeps 8 MB.

**Imports larger than 100 MB are refused before they upload**, with how to split them, instead of
an opaque error from the proxy. An import the server cancelled no longer shows as finished.

**The projector's node fingerprint showed as a property.** Every node projected from version
control carried `gvHash`, the projector's own bookkeeping, among its user properties in the canvas
and in exports. It is now reserved like the projector's other fields.

**A request that allocated a lot stalled every other request on its worker.** Each full garbage
collection walked the whole heap the server builds at startup (about 300,000 objects, 140–180 ms
on the event loop), and a large export set one off about once a second. That heap is now frozen
once startup finishes, and those collections take a few milliseconds.

**Saving a view from the wizard deleted its display rules**, and anything else its reference
layout carried beyond layers and placements, because the layout write replaced the reference
layout wholesale. The wizard now carries them through, as the canvas already did.

**Publishing a draft dropped layout fields the layout merge didn't know about.** Any
`referenceLayout` field beyond layers, placements, display rules and default sort was lost when a
draft's layout went live. Such fields are now merged three ways like the rest.

### Security

**Views waiting in a draft stay private until it goes live.** Every query that lists, counts or
facets views now goes through one live-view filter, and a structural test fails the build if a
new query of the views table skips it. That includes the analytics, popularity, search-facet and
workspace-count paths. Such a view can't have its visibility changed, or be put up for
publication, until its draft goes live.

**An uploaded file is untrusted input, and is treated as such.** View files are capped at 64 MB,
200 views, 250,000 placements and 64 levels of nesting. Packages are capped at 100 MB, and their
data at 2 GB decompressed however the archive describes itself. Every part is checked against the
package's checksums, and a part changed after export is reported. An upload is kept for 24 hours,
for the person who uploaded it only. Imports pass the same gates as building a view.

### Upgrading

Three migrations, all additive: `20260923_1000_view_versions` adds `views.portable_id` (stamped on
existing views in batches) and the `view_versions` table, and widens the view-activity actions.
`20260925_1000_view_draft_stage` adds `views.draft_branch_id` and the staged-import columns on
`view_layout_overlays`. `20260926_1000_object_store` adds the two tables that hold import and
export files (`object_store_objects`, `object_store_chunks`). Existing views get no versions up
front; each gets its first the first time it is needed.

Nothing changes for users on upgrade: the feature is a preview and ships off. To try it, turn on
Admin → Features → **View versions, import and export**.

The transfer routes run under a new 120-second timeout tier (`HTTP_TIMEOUT_VIEW_TRANSFER_SECS`),
below nginx's 180 s. Package uploads wait in the object store under `transfer-uploads/` and the
versioning worker prunes them after a day. nginx's `client_max_body_size` (100 MB) already matches
the package limit.

Import and export files now live in the database: `OBJECT_STORE_BACKEND=database` is the new
default (`local` keeps the old per-pod directory, for a single-instance setup), and the versioning
worker's daily pass sweeps files older than `OBJECT_STORE_TTL_HOURS` (24).

Streamed exports need their proxies to let a long download run. The frontend's nginx has a new
location for the two export stream routes (`proxy_buffering off`, `proxy_read_timeout 3600s`);
every other API route keeps its 180 s. The GKE BackendConfigs' `timeoutSec` goes from 180 to 3600
(frontend and viz-service), and the Helm ingress's `proxy-read-timeout` from 180 to 3600: the app's
own tiers still end every other request first. The export stream routes are exempt from the
request timeout, like server-sent events. New settings, all optional: `GRAPH_EXPORT_CONCURRENCY`
(2 per pod, shared by its worker processes through lock files in the temp directory; size it to
the CPU cores a pod can spare), `GRAPH_EXPORT_SLOT_WAIT_SECS` (900), `GRAPH_EXPORT_MAX_BYTES`
(20 GiB, the most one export may stream), `GRAPH_EXPORT_PLAN_BUDGET_SECS` (20, how long a plan
counts before answering without exact counts) and `GRAPH_EXPORT_PAGE_SIZE` (2,000 rows per read).

### Known limitations

- **Entity identifiers are not rewritten between environments.** A view matches where the
  environments use the same URNs; anything else shows as not found and can be remapped by hand.
- **Files are not signed.** The hashes prove a file wasn't changed after export, not who exported it.
- **A package brings its data with one of its views**, because a draft belongs to one view. Import
  the package's other views afterwards with **View only**.
- **An import is one file of at most 100 MB.** An export has no such limit, so a large one is
  imported back in parts.
- **A live export isn't a snapshot.** A data source without version control has no commit to pin,
  so a change made while its export downloads may or may not be in the file.

---

## [Unreleased] — The cluster window, and the names a graph can hold

### Fixed

**A rebuild's writes were budgeted against the wrong ceiling, and the cluster voted the
master out.** Writes ran under a 60-second default raisable to 600, on the reasoning that
"the server clamps every query at its own `TIMEOUT_MAX` anyway" — true for a standalone
instance, and the wrong limit in cluster mode. `TIMEOUT_MAX` says how long FalkorDB will
let a query run (120 s as shipped); `--cluster-node-timeout` says how long the OTHER
masters wait before voting this one out (15 s as shipped), and the second is eight times
smaller. FalkorDB blocks the client for a query's duration, and Redis force-unblocks a
blocked client when the instance changes role — so a long write raced the election and
returned `-UNBLOCKED force unblock from blocking operation, instance state changed (master
-> replica?)` with no pod having restarted. Every query budget is now derived from the
failure detector (40% of it, floor 2 s) and clamped at the boundary, so the pipeline's
batches, the bulk loader's, the versioning projector's and a `writeTimeoutS` raised on a
running job are all bounded. An operator cannot raise past it. A batch that needs longer is
aborted by the server, halved by the pressure ladder and re-issued — an ordinary in-run
retry where it used to be a failover. The ceiling is a WRITE ceiling and nothing else:
FalkorDB dispatches `GRAPH.*` to a module thread pool while the main thread keeps answering
the cluster bus, so a long read cannot cost a vote — only a write, which holds the write
lock, can. Clamping reads to it cut the canvas's own 15-second children query, the 30-second
stats scan and the aggregated ladder's 36 seconds down to 6, turning ordinary slow reads
into errors. Reads run on their own budget, and the generic read default is 15 s to match
the canvas.

**The clamp depended on an environment variable that was set nowhere.** A production
cluster running nine nodes at a 15-second failure detector had a ConfigMap that predated
`FALKORDB_CLUSTER_NODE_TIMEOUT_MS`, so the deployment that needed the clamp most silently
did not get it — and the client used its 3-second fallback for every failover wait, park
and `Retry-After`. A safety limit that disappears when a variable is missing is not a
safety limit. The window now comes from `CONFIG GET cluster-node-timeout` read off the node
itself (the smallest any node reports, since the clamp must hold for every shard), with the
env as a mirror until a node answers, and an assumed 15 s announced once at `WARNING` when
`FALKORDB_MODE` says cluster and neither has. No clamp at all now applies only to a
standalone or sentinel deployment. The cluster overlay declares the value, and a test fails
the build if it disagrees with the shards' own `--cluster-node-timeout`.

**A demotion was retried into rather than waited out, and cost the whole run.** There is no
redis-py class for `-UNBLOCKED`; it arrives as a bare `ResponseError`, and the role-changed
check matched only on class name — so the one branch that fixes a demotion in under a
second was skipped for exactly the case it exists for. The branch was also too short to
reach one: three retries with NO WAIT AT ALL, never reading the backoff schedule its own
cap came from, then the raw error, which spent a job retry. A retry re-runs EXTRACT and
COMPUTE from zero, and the attempt budget only resets when `processed_edges` passes its
high-water mark, which a from-zero re-run never does — so one routine shard rotation became
three hours of repeated work and then a failed job. `-UNBLOCKED` is now matched by message
on the verb alone, and a write waits on the same ladder a refused connection gets (17.5 s
in cluster mode) before raising `ProviderFailingOver`, so the job parks with its checkpoint.
A read keeps the short path deliberately — its wall clock is sized for the transient window
only, so an escalated ladder there would surface as `asyncio.TimeoutError`, which nothing
reads as a failover.

**The idle reaper closed a provider underneath a running rebuild.** "Idle" was measured
from the checkout stamp and nowhere else, and a worker checks out once per job — so any run
longer than `PROVIDER_CACHE_IDLE_TTL_SECS` (900) read as untouched since minute zero.
`inflight_ops()` did not save it: that answers "busy this instant", and Compute is the one
stage that issues no graph I/O at all. The reaper now takes the later of the checkout stamp
and the provider's last completed operation, and the worker ConfigMap raises the TTL to
7200 — the code fix alone cannot cover a Compute that exceeds the TTL with nothing in
flight. The web tier keeps 900.

**A graph filled all 65,534 of its property names with source metadata keys, and the first
rollup write found room for none of the nine it needs.** FalkorDB numbers property names
with a 16-bit id per graph and never frees one — ids are minted in
`GraphContext_FindOrAddAttribute`, the only removal is an undo-log rollback, and the RDB
encoder saves every key, so only `GRAPH.DELETE` discards the map and a purge frees nothing.
The raw data did not land fine WHILE the rollups failed; it landed FIRST and took every id.
Nothing staked a claim on the platform's behalf: `ensure_indices` would register five of
the nine as a side effect of its edge-index DDL, but it is dispatched fire-and-forget so a
bulk loader racing it wins, and its failures are collected and swallowed by contract. Both
writers now reserve all 38 platform-owned names before their first data write, via one
`:_PropReserve` carrier node deleted in the same pass — the name is registered by being
written and never freed, so the property that causes the problem is the one that solves it.
The carrier's label costs no attribute id, and the attribute map is shared between node and
edge properties, so a node reserves the rollup EDGE names too. The reserve reads what is
registered first and no-ops when the platform is covered, so it is self-healing across a
drop or an out-of-band recreate rather than latched to a provider instance.

**Reconcile scanned a 7.8M-edge cube under the write lock while its index was still
building.** FalkorDB populates indexes in the background and a graph read back off disk
rebuilds them the same way; the readiness wait gave up after sixty seconds and proceeded,
so every keyed delete was a full pass over the cube — which the cluster's failure detector
reads as a dead node. Reconcile now asks `db.indexes()` and, above 100,000 existing rollup
edges, waits for what is left of the job's wall clock (never less than one hold) and then
stops with `MaterializationStoreUnstable`, checkpoint kept, rather than scanning. An absent
index stops the same way. A small cube still proceeds after the sixty-second wait. The wait
heartbeats and `run_stats.index_wait_s` records it.

**A missing replica had the same answer as a sick one, and every node drain killed the
run.** A rebuild harms replication by outrunning an attached replica or by writing through
the fork that streams one back — neither needs a replica to be away. The shipped cluster
overlay is 3 shards × (1 master + 1 replica), so every drain, rolling upgrade and OOM kill
took out the only replica a shard had and the rebuild held, then died. The hold could not
buy what it claimed: a partial resync needs the master's backlog to still hold every byte
written while the replica was away, and a rebuild writes past that in seconds. Absence now
gets a five-minute grace and then the run carries on, recording `replicas_forgone`. The
grace is judged on how long the replicas have been MISSING, never on the age of the hold —
an episode can begin as lag, and a run holding twenty minutes for a replica that is behind
would otherwise forgive an absence it had watched for one turn. Replicas fully back re-arm
it, and an absence this run caused by pushing a replica toward the drop limit is not
forgiven at all.

**Cancel was not noticed during Compute.** Every other cancel check sits on a query and
Compute issues none, so a Cancel was not seen until the stage ended — on a large cube,
fifteen minutes of the UI showing a job the operator had already stopped, with the clock
running. Both merge loops already yielded every 1024 / 4096 pairs and simply never asked.

**A node that refused the index DDL made every reader re-issue all 128 statements.**
`ensure_indices` is on the interactive read path, calls the graph handle directly (so the
semaphore, the breaker and the admission controller apply to none of it), and nothing
serialised concurrent readers. When the NODE refused rather than the statement — no in-sync
replica, a dataset still loading, a shard mid-failover — every statement failed, the
success memo was never written, and the next cache miss ran the whole set again for as long
as the condition lasted. The sweep now stops at the first statement the node refuses,
writes a short-lived backoff key (`FALKORDB_INDEX_BACKOFF_S`, 120) where every pod looks,
and admits one sweep per pod with later arrivals skipping rather than queuing. A per-query
memory ceiling and a SERVER-aborted deadline stay deterministic for that statement and keep
running the set; only the CLIENT deadline defers.

**Every versioning read went out write-flagged and was refused during a node restart.**
`-NOREPLICAS Not enough good replicas to write` is a per-command refusal and `GRAPH.QUERY`
is write-flagged whatever the Cypher inside it says, so reconcile counts, the bootstrap
copy's reads and `/graph/neighbors` — all pure `MATCH`/`RETURN` — were refused alongside
the writes, with the raw text reaching the UI. They go as `GRAPH.RO_QUERY` now. This is not
a routing change: no `GRAPH.*` command is in redis-py's read table, so these still go to
the primary that owns the key. The projector's pre-drop probe and the bootstrap's phase-1
count stay write-flagged deliberately, each pinned by a test, and the one real behavioural
gap is closed — a read-only call that meets `Invalid graph operation on empty key` re-sends
the same statement as `GRAPH.QUERY` rather than guessing an empty result, because an
aggregate answers `[[0]]`, not `[]`.

**A full-cube rebuild was OOM-killed at 4Gi.** The accumulator is one dict entry per
DISTINCT rollup cell at roughly 100 bytes and the cube grows as edges × depth², so a few
million cells costs over a gigabyte. The memory-aware flush bounds that INSIDE the merge
loops; the end of a run builds a second full copy of the key set to report and reconcile
what it wrote, where no flush can fire, so the peak is not the flush line. The production
aggregation worker goes to 2Gi requests / 12Gi limits.

**Refresh counted one more data source than the tab lists.** Ingestion → Data Sources
reported "Refreshing all 129 sources" over a list of 128. Each provider's discovery cache
holds one empty-string row — the list-all sentinel, whose payload is the inventory of graphs
rather than a graph — and `jobs_queued` added it to the per-asset fan-out, so the toast was
the asset count plus one on EVERY refresh, for every provider. It now counts assets; the
sentinel's job id is still returned for callers that track it. The same row was also filtered
after the capped query rather than in it, so a provider at the 200 cap returned 199 assets and
`truncated` could never be true. Two other outcomes had been rendering as one: a provider with
nothing cached yet now says its sources are being looked for, and a queue that is down says so
instead of claiming a refresh it never queued.

**A newly created graph stayed invisible after a refresh.** The asset list re-fetched only
while the backend reported `computing`, which is the cold-cache state — a provider that
already has a list is served its previous one as `fresh` or `stale` with `refreshing` set,
never `computing`. So nothing polled while the inventory job ran: the re-list at the end of
a refresh raced that job and usually landed on the same stale payload, and the new graph did
not appear until the 30-second staleness lapsed with a remount or the window regained focus.
The list now also polls on `refreshing` — the worker's own dedup claim, released on success
and on failure — so it follows the inventory job to its result and stops there.

**Refresh skipped the very sources it had just discovered.** The per-asset fan-out was built
from the discovery cache's per-asset rows, and a graph that had only just appeared in the
provider's inventory has none — so "Refresh all N sources" queued nothing for it, on that
click and every later one, until something else happened to give it a row. It now fans out
over what the provider currently LISTS, unioned with the rows that exist, listed first so a
new graph is never pushed past the 200 cap by a stale row for one that has since been
deleted. An explicit `assetNames` request is still intersected against that set, so
arbitrary names cannot seed stub cache entries.

**The control plane's copy of the graph-store limits route could not be called.** It passed a
registry argument that `apply_graph_store_limits` does not take, so every PATCH against it
raised `TypeError: takes 3 positional arguments but 4 were given` — which neither of the
route's two excepts catch, so it surfaced as a 500. The web tier's copy of the route was
always correct; the endpoint tests monkeypatch the function away, so they only ever pinned
that one. A stub carrying the real signature now pins both.

### Security

**A `PATCH` body could forge an entry in the audit log it writes.** `GraphStoreLimitsPatch.actor`
is written verbatim into `graph store limits on X set by ACTOR`, and a CR or LF in it would
append a second, fabricated line. The web route overwrites `actor` with the authenticated
admin, but the control plane's copy of the route takes the body as given. Refused at the
schema, which both routes share.

### Changed

**The native property budget default goes from 8,000 to 50,000, and can be raised per graph
store.** With the platform's names reserved the budget no longer protects the platform; its
only remaining job is to stop a graph becoming un-ingestable, and a registered name on few
nodes costs almost nothing because attribute sets are sized by PRESENT attributes rather
than registered names — which makes a generous default strictly safer than a tight one. A
graph store whose sources carry unusually wide key sets can set `nativePropertyBudget` on
its PROVIDER config. Not per data source: that is a lower privilege, and every name the
budget admits is permanent, so a data-source-level setting would let that role pin a graph
to a hundred names and make nearly every key on it unsearchable for good. Both merge paths
drop a data source's attempt to set it, with the same guard as `cacheConnection`.

**The attribute pre-flight refuses only a graph that cannot register the names the run
writes.** A fixed 500-name margin refused any graph within 500 of the ceiling — including
one already holding rollups written by this pipeline, where every name the run writes is
registered and the rebuild would have completed. The pre-flight now reads the registered
names and asks the one question that decides it, naming the missing names and the room when
it refuses. A graph at the ceiling that can still be rebuilt carries an
`attribute_names_exhausted` advisory instead. A drift test pins the hand-kept name sets to
the Cypher the pipeline issues and to the declared edge indexes.

**A re-trigger can put the last run's settings back — as a control, not a default.** The
dialog still opens on the configured defaults, because replaying a job's frozen tuning is
how a graph that failed under bad settings kept failing under them. But a run dialled in by
hand and WORKING had to be re-entered knob by knob from a screenshot. `overridesFromRun`
reads what the run actually recorded and the dialog offers it beside a line saying why it
is not already loaded. Rollup storage comes across too, because a run forced to full detail
must come back forced rather than resolved against today's default. The control is absent
when there is nothing to put back.

**A manual trigger opens on Balanced and states the replica acknowledgement.** With nothing
stored, every profile knob was undefined, no profile matched, and the operator was shown
"Custom" over settings that were exactly Balanced. Nothing about what runs changes —
Balanced's knobs ARE the server's environment defaults. It deliberately does not write
`materializeFinePairs` (that would overrule a fleet that had chosen Auto) and does not seed
through a missing settings fetch.

### Added

**`attribute_limit` is a typed, terminal failure with its own guidance.** The category is
unresumable, has a drawer explanation and a fleet facet, and the store refusing a name
mid-run is classified the same way instead of entering the pressure ladder. It is
registered as a logical exception: as a bare `RuntimeError` the circuit breaker counted it,
so three ingest attempts into a full graph would have opened the breaker and taken the data
source offline for reads, which work perfectly well on such a graph. The guidance names the
two recreate paths — Data health → Rebuild for a versioned source, and `GRAPH.DELETE` plus
the loader plus `signal_data_changed` for a direct load — instead of Purge, which frees no
name.

**The property-name count is on screen.** The capacity card and chip show
`N of 65,534 property names` from the last completed rebuild, and the drawer's technical
block gains a Property names row. New `run_stats` fields: `attribute_names`,
`attribute_names_room`, `index_wait_s`, `write_timeout_s`, `replicas_forgone`.

**The `propidx` schema and its client, wired to nothing.** Phase 1 slice A of
`docs/PROPERTY_STORAGE.md`: a Postgres schema holding the complete user property bag with
one LIST partition per physical graph and an expression GIN over a case-folded copy, plus
`PostgresPropertyIndex` — identity, digest, the unnest upsert with a content-hash skip
guard, the epoch sweep, the load lifecycle and the read side a predicate router will use.
Nothing imports it on any request path and the graph's behaviour is unchanged. The design
record itself is the substantive part: it weighs four architectures, states the invariant,
the write-ordering contract, routing, the read path per capability, the migration modes (a
graph at the ceiling flips with zero graph writes), the cost model at a million nodes, and
what is honestly lost.

### Upgrading

**Full detail:** `docs/RELEASE_NOTES_2026-09-15_falkordb-cluster-and-property-names.md` —
what was wrong at each layer, the value table, rollout order, verification, and the knob
that turns each piece off.

**Confirm `TIMEOUT_MAX` is configured on every shard.** FalkorDB honours a per-query
timeout on WRITES only when `TIMEOUT_MAX` is set; without it the server keeps executing
after the client gives up, still holding the write lock — and the derived ceiling then
bounds only what the client waits for, not what the node does. This is the one prerequisite
the clamp cannot check for itself.

**Apply the cluster ConfigMap and check the shards agree.**
`FALKORDB_CLUSTER_NODE_TIMEOUT_MS: "15000"` must equal the shards' own
`--cluster-node-timeout`. A test fails the build if the overlay and the StatefulSets
disagree, but a hand-edited ConfigMap in a live namespace is outside its reach. If the
deployment runs a different node timeout, set this to that value — the clamp is a share of
whatever is real.

**Apply the worker ConfigMap** for `PROVIDER_CACHE_IDLE_TTL_SECS: "7200"`. Worker only — do
not add it to `viz-config`. **And the production resource patch** for the aggregation
worker's 2Gi/12Gi, after confirming the node pool can still schedule it.

**A graph already at the ceiling has to be recreated.** No code in this release can fix it:
ids are never freed and a purge frees none. Versioned source → Data health → Rebuild, which
drops the graph and re-seeds from the version store under the budget. Direct load →
`GRAPH.DELETE` on the shard that owns it, run the loader again, then `signal_data_changed`.
The second ingest spends its ids differently because of the budget and the reservation, so
the recreate is correct by construction. Runbook in `docs/AGGREGATION_PIPELINE.md`.

**Nothing requires the `propidx` schema.** The Alembic revision creates it; no code imports
it.

### Known limitations

- **A key past the native budget is stored as a value in `propertiesRaw` and shown in the
  Properties panel** — it is unreachable only by search, sort and predicates. This was
  described as "silently dropped" in code and two documents and is corrected everywhere;
  the engine does not drop a name either, it refuses the write.
- `backend/scripts/migrate_native_properties.py` writes native properties without
  consulting the budget, so running it on a graph near the ceiling can still exhaust it.
- `backend/tests/integration/test_property_index_live.py` runs nowhere in CI — it needs a
  live Postgres 16 via `PROPIDX_TEST_DATABASE_URL`, and it is the suite that found all
  three `property_index.py` defects.
- Phase 1 slices B and C of `PROPERTY_STORAGE.md` are paused, on the evidence of one
  source. The reservation plus a 50,000-name budget make a graph un-exhaustible in
  practice; check `db.propertyKeys()` on the other sources before building the rest. Until
  that is decided, `propidx` is dead weight.
- The cube estimator over-counts on a DAG: `_anc_count` sums over parents instead of
  unioning, so it counts shared ancestors once per path, and leaf closures stop being
  memoised past 400,000 nodes. `maxCubeEdges` is inert for a forced cube — the forced branch
  returns before the ceiling is read. All documented; none fixed here.

---

## [Unreleased] — Analytics, and measuring value rather than attention

### Added

**The capacity harness runs distributed in Kubernetes, and stops
under-measuring.** Two faults made a run's number untrustworthy. Every
scenario fired each request once and counted a non-200 a failure, so at
saturation the harness's offered load went *down* — a real client retries a
429 or a `Retry-After` 503, and the real system's load goes *up*. It reported
a ceiling below the real one and could not reproduce retry amplification at
all; `loadtest/lib/retry.py` now mirrors the frontend's retry model, filing
retries as their own stat rows so amplification is visible rather than
averaged away. And a generator co-scheduled with what it measures reports its
own ceiling as the system's, so `deploy/k8s/loadtest/` schedules one worker
per node (required, not preferred — a plausible wrong number is worse than a
pod stuck Pending), away from `viz-service` and `falkordb`, with CPU requests
and not only limits.

**A load test can now fail because the limits stopped holding, not only
because it was slow.** The write-admission cap is fail-open by design, so the
state immediately before a node is over-admitted looks from outside exactly
like a healthy run: latency fine, failure rate fine, cap not capping. A sweep
gated on the CSV alone passes it. `make sweep` brackets each tier with a
counter snapshot when `SYNODIC_METRICS_URLS` is set and fails on any increase
in `aggregation_slot_fail_open_total`, so a failure names the concurrency at
which the cap stopped capping. Governor holds, slot waits, read-pressure
yields and write-budget refusals are reported and never failed — those are
the protection working, and a gate that goes red when the system defends
itself is a gate somebody switches off.

**Job History says where a run failed, how far it got, and what earlier
attempts did.** A run that died in APPLY showed `edgeCoveragePct` on the list
— `processed / total`, which is ~100% the moment EXTRACT finishes — so a
failure read as a hundred percent success, in emerald. It says the stage and
the overall percent it stopped at now. The failed stage draws how far into
itself it got rather than drawing empty, and the error block carries the
typed cause the server had already classified and nothing rendered.

**Resuming a failed job no longer erases why it failed.** A job row is a run
and a run has many attempts, but every per-attempt field was overwritten in
place: resume cleared the error, reset the retry count, and a fresh ledger
replaced the sealed one. `run_stats.attempts` keeps the attempts that did not
succeed — stage, progress, typed cause, error, writes, and a trimmed ledger —
archived at the next attempt's start so a worker that died without reaching a
terminal block is captured too. A successful attempt is never stored (it is
the run record), so a healthy row is unchanged; `AGGREGATION_ATTEMPTS_KEPT`
(default 20) bounds a troubled one.

**Resume says what it will redo.** What it skips depends on the cursor's
phase: nothing if the run died scanning, the ranges already compared if it
died comparing, and every aggregated edge already written if it died writing.
The scan and the rollup computation always re-run first, so the bar starts
from zero and climbs back — the resume working, not failing, which is what it
used to look like.

**A run's progress bar tells the truth about resumes and retries, and the
estimated finish stops lying on them.** `progress` was floored at the row's
previous value so the bar never moved backwards. That put it in permanent
disagreement with `processed_edges`, which was never floored and does reset:
a resumed run showed a bar at 75% beside "0 / 500,000 edges scanned". The
floor was covering for a bug — `resume_processed` / `resume_created` were
passed by the worker, forwarded by the provider, accepted by the pipeline's
entry point and then **discarded**, so the documented "a resumed job's
progress continues from its last checkpoint" never happened. All three
layers of dead plumbing are deleted and both copies of the floor (the
worker's and the API live-state overlay's) are gone: progress is the current
attempt's position and can move down, which the stage rail already explains
with "restarted ×1".

`estimatedCompletionAt` — what the explorer banner, Freshness and the
workspace dashboard show — no longer extrapolates `elapsed × (100 − pct) /
pct` from one percentage. That is only right if every stage runs at the same
rate, which is exactly false, and on a resumed run it was wrong twice over:
the percentage was held up by the floor and `elapsed` ran from the FIRST
attempt's start, so a job redoing two hours of work reported forty minutes
left. It projects off the step ledger against the previous completed run
now, the same rule Job History already used, with the baseline pre-fetched
once per page for the running rows only. **A run with no comparable previous
run gets no estimate at all** — the honest answer, and the running stage's
own "3 of 12 scan ranges, 9 left" is better than a clock time nobody can
stand behind.

**What changed since the last run, and a run you can paste into a ticket.**
Both runs record every knob AND where its value came from, so *Run settings*
now lists what moved — and says whether the pipeline tuned itself (`Learned
from last run`, the previous run hit pressure and carried the narrower value
forward) or a person did. And **Copy record** puts a run's whole record on
the clipboard as text: the node it wrote, every stage with its state,
duration, share and how far it got, the result, the settings, what the ladder
adapted, the advisories and the error. All of it was already on the page,
across four disclosures, which is why attaching it to a ticket used to mean a
screenshot.

**Where a run's wall clock went, and whether one stage is growing.** A
finished run shows each stage's share of the run under its rail — the
durations were already there, the share is what reads at a glance, and it is
where the surprise usually is: on a graph with a slow fingerprint, Prepare
and Finish together can be most of the run. The data-source card draws the
same split as one column per run beside the sparkline, each scaled to its own
duration, so a stage that is growing shows as a band widening across the
columns instead of as one number in one expanded row.

**Job History answers "what else is writing this shard right now".** The
first question during the memory incident, and no page could answer it: the
Graph store page knew nodes, Job History knew jobs, and the two never met. A
run now records the node it writes (`run_stats.node`) from its first
checkpoint with a measured reading, re-read every checkpoint so it follows a
failover. Job History groups the running rebuilds by it and flags a master
more than one is writing — bounded by the reservation ledger, two write slots
per node and the pacing floor neither of them gets, but each still slower
than it would be alone, which is usually the answer to "why is this run
slow".

**Job History compares a run to the last one, stage by stage.** Per-stage
durations answered "how long did this take"; the question an operator has is
"is this getting worse", and both runs carry the same ledger. A finished run's
segments now carry an arrow against the same stage on the last completed run
(only when the change is big in percent AND in seconds — a stage that went
from 1s to 2s doubled and means nothing). A running stage well past its own
last time says so outright, which is the "stuck or just slow" question the
overall percentage cannot answer. And a data-source card names the stage its
recent runs keep dying in: a source failing in Apply is out of room on its
shard, one failing in Extract has a scan it cannot finish — the same red rows,
two different problems.

**Two rebuilds on one master no longer both decide the node is theirs.**
`writePacingMinRatio` is the floor a run drops to when the graph store node
has room to spare. It was decided from the node's own reading, which two
rebuilds on two graphs of one shard read identically — so both took the floor
and the master got twice the write rate either of them believed it was asking
for. That is the memory incident's shape reached from a second direction, and
neither the per-graph lease (different graphs) nor the reservation ledger
(memory, not rate) closed it. The floor is now only for a node this run has to
itself: the governor reads the node's reservation ledger on its own cadence,
and any other holder puts the run back on the configured ceiling. The running
job says so on its Steady load line, because a run that is not at the floor
otherwise just looks slow.

**Interactive-read pressure on one shard slowed rebuilds on every shard.**
The web tier stamps a key when a read starves and the writers stretch their
pause while it lives. It was keyed by the connection config's host:port — a
seed address on a cluster — so a queue-full on shard-0 made a rebuild on an
idle shard-2 yield for thirty seconds, for nobody's benefit. Both halves key
by the node that owns the starving graph now, resolved from the client's
current slot map at no round-trip cost.

**None of the protections could be seen in production.** The metrics façade
had been no-op since it was written — nothing ever called `set_backend` — and
there was no scrape endpoint anywhere. So every counter in the codebase went
to a DEBUG log, and the write governor, the admission slots, the pacing model
and the write budget were observable only per run, after the fact, one job at
a time in Job History. That answers *did this run go badly*. It cannot answer
*are we trending toward the incident*, which is the version of the question
that leaves time to act.

A real backend now installs in every process that emits — web tier, control
plane and the aggregation worker, which raises most of them. No new
dependency: `prometheus_client` is not in requirements and this does not add
it, because the text exposition format is a few lines and a metrics layer is
a poor place to take on supply-chain risk. Cardinality is capped at 500 label
sets per metric and the overflow is itself counted, because the classic way
an observability layer takes a service down is one unbounded label — which,
in a file whose whole purpose is preventing that class of failure, would have
been its own punchline.

Six signals, at points that already existed:
`aggregation_slot_fail_open_total` (**the one to alert on** — a rebuild
waited out the full slot deadline and proceeded anyway, so the cap has
stopped capping, separated by `reason` into contention and a dead bus),
`aggregation_slot_waits_total`, `aggregation_governor_holds_total` with hold
seconds by reason, `aggregation_write_budget_refusals_total`, and
`aggregation_read_pressure_yields_total`.

The endpoint is **off until an operator turns it on** (`METRICS_ENABLED`,
optional `METRICS_TOKEN`). It reads internal state — node endpoints, hold
reasons, fleet load — and this deployment has been bitten before by a surface
that was open because nobody chose to close it. The backend installs
regardless, so switching the endpoint on shows real numbers immediately
rather than starting from zero at the moment you most want history. The
worker gets a small server of its own on `METRICS_PORT`: it has no HTTP
surface otherwise, and counted in a registry nobody can reach is the same as
not counted. Every part of it fails safe — a worker that cannot bind its
metrics port still processes jobs, and no emit can raise into a caller.

**The identity stamp was the last thing hammering a node flat out.** For any
source whose nodes are keyed by something other than `urn` — an onboarded
third-party graph keyed by `id`, say — the conformance stamp is a write pass
over the *whole node ID space*, on every run. It is the heaviest single thing
a rebuild does, and it went out at full speed: no pacing, no slot, no
governor, in a preamble that ran **before the admission controller was
attached**. Every other write path on this branch was rebuilt to stop exactly
that shape of load taking a master down; this was the one place nothing was
watching.

The controller is now attached before the preamble rather than after it, which
gates the ~131 index statements too and changes nothing else — nothing there
reads it until it writes. Each stamp chunk takes the per-node write slot, and
the gap after it is a share of the time that chunk took
(`AGGREGATION_IDENTITY_STAMP_PACING_RATIO`, 0.5; set 0 to restore the old
flat-out timing exactly). What it writes is untouched: same query, same
params, same 50,000-wide slices, same per-batch tolerance, same return — pinned
by tests in both directions, because a change to the slicing would silently
skip nodes and only surface months later as a lineage edge that never
attached.

It also heartbeats now. Nothing between a job flipping to `running` and the
pipeline's first checkpoint touched `last_checkpoint_at`, and the stuck-job
reconciler reads 300 seconds without one as a dead worker — so pacing this
pass without a heartbeat would have reaped healthy jobs on precisely the large
graphs the pacing protects. As a side effect *Preparing* now shows real
numbers, where an onboarded graph used to sit at nothing for minutes.

**The live pipeline test runs in CI against a real FalkorDB.** Every backend
job ran `-m "not integration"` and no workflow started an engine, so the whole
rebuild pipeline was proven against in-memory fakes — our control logic, never
FalkorDB's actual behaviour. A new job stands up the same engine version
`docker-compose.yml` ships and runs the live suite: case-fold matching against
real per-label URN indexes, an unchanged re-run writing nothing rather than
wiping good edges, a resume past every computed key still creating every
missing pair, and the `db.indexes()` shape the readiness probe reads.
Informational until it has a track record, then promote it.

**A run whose worker died left two records lying.** Every terminal path
inside the worker passes through one `finally` — seal the step ledger,
release the source on both mirrors, emit the terminal event. Nothing reaches
it when the worker itself is gone: an OOM-killed pod, an evicted node, a lost
dispatch. Those rows are reaped from another process, and those reapers wrote
`job.status` and little else.

So the **ledger** kept a step marked `running` forever, and both readers of
"where did this die" — `failed_stage` on the server, `stoppedStage` in Job
History — look for `failed` or `cancelled`. A crash-killed run therefore
reported NO failure stage anywhere, and the data-source card's "this source
keeps dying in Apply" tally skipped it entirely: exactly the runs worth
counting, invisible. And the **source row** kept `aggregation_status` at
`running`, which the freshness column reads straight off and the stale-marker
reconciler treats as in flight — so a source reaped this way was deferred on
every tick, forever, and never retried. `cancel()` already documented that
rule and followed it; six other paths did not (the reconciler's four, the
scheduler's watchdog, and crash recovery's cancelled branch).

All six now close a run the way the worker's own `finally` does. The sealed
stage keeps its own counters, so the rail still draws "9,000 of 12,000" for
the stage it stopped in, and the rest of the run record — the writes the
breaker's converging check reads — is untouched. Every read fails open: a
reaper that raises would leave the row `running`, which is the state it
exists to clear.

**"Rebuild failed" is no longer the answer for a dead pod.** Two new failure
categories, keyed off stable message prefixes rather than prose, in the
convention `write budget:` established. **Worker died** says the process
running the rebuild vanished — the run was healthy, everything it wrote is
durable, the checkpoint is intact, and Resume continues from it. **Never
started** says nothing ever claimed the queued row, so the fix is the worker
fleet and re-triggering first just queues another row nothing will claim.
Both used to read as `unknown`, the least actionable bucket there is — or,
for the watchdog's old wording, as `timeout`, which sends an operator to
raise a stall window that was never the problem. No time limit brings back an
evicted pod.

**A failed run now teaches the next one.** `observed_tuning` — the narrowest
scan width a run needed, whether it had to read serially, the reconcile
strategy it switched to — was written only when a run COMPLETED. So a rebuild
that spent an hour halving its scan width down to 500 under memory pressure
and then died taught the retry nothing, and the retry started wide and hit
the same wall. It is the run with the most to teach. The two paths still
differ where they should: a clean run writes `{}` and clears the previous
lesson, because it proves the narrowing is no longer needed; a failed run
writes only a non-empty lesson, so a failure for an unrelated reason — a dead
node, a missing ontology — cannot erase a valid one.

**The control plane stopped fingerprinting every graph, every minute.**
`AggregationScheduler._tick` held a second, older drift detector beside the
probe lane: for every ready source, every 60 seconds, serially, it fetched a
provider and fingerprinted the live graph. Its docstring said "for each due
schedule" but the SQL had no due predicate — `aggregation_schedule` was stored
on the row and never consulted — so a source scheduled daily was probed every
minute like all the rest. That is the constant-time counters, `4 + labels +
types` round trips per source, a few thousand queries a minute across a few
hundred of them on the very threads that serve the canvas, in a tick that then
cannot finish inside its own period; and it falls back to three unbounded scans
(nodes, edges, and a full pass over every node's tags) on any graph whose
counters cannot answer, where the client gives up after 5 s while the query
keeps its own 30 s server budget and the node burns a query thread on a result
nobody will read. None of it bought anything the two lanes built for this do
not already do on a per-source cadence — the probe (the same constant-time
counts, deduped by a claim window) and the reconcile sweeper (those cached
counts against a baseline that excludes `AGGREGATED`, capped at 200 sources and
a bounded number of actions per tick, where the deleted loop signalled every
drifted id in one uncapped pass). The loop is gone; nothing in the tick touches
a graph now. The cost, stated plainly: a change that leaves every entity- and
edge-type count identical is no longer seen as drift — the scan fallback was
the only thing that could see it, and only on the graphs it could finish — and
waits for the next real change or a manual rebuild. Rollups are idempotent, so
that means slightly stale rollups, never wrong ones.

**Nothing capped what a rebuild READ from a graph store node.** Write slots
bounded the writes; the scans were unbounded — and a rebuild reads far more
than it writes (EXTRACT scans every lineage edge, RECONCILE the whole stored
cube). All of it runs under read-from-master-only, deliberately, because the
pipeline reads what it has just written, so none of it lands on the replicas
that absorb interactive reads: it lands on the master, against the same small
`THREAD_COUNT` the canvas queues behind. With `WORKER_CONCURRENCY` jobs per pod
across an autoscaled fleet that is tens of concurrent range scans on one
master, and the read-pressure signal only reacts once users are already
starving. A per-node scan semaphore (`FALKORDB_ENDPOINT_READ_SLOTS`, default 4,
separate from the write slots so neither queues behind the other) is the
preventive half. It is taken around the leaf query only — not the retry loop, so
a node failing over holds no slots, and not the sub-range walk, so a scan never
queues for its next slot while holding the last — and keyed by the node the
run's own shard reading names, taken before the first scan rather than the first
write, since every scan-heavy phase runs before any write.

**The per-node write-slot cap was per CLUSTER.** The semaphore that keeps
aggregation writes from taking every query thread on a node was keyed by the
connection config's host:port — a seed address on a cluster, shared by all
three shards. One semaphore covered the whole cluster: two rebuilds on two
different masters contended with each other while nothing bounded either
master on its own. It is keyed by the node the caller's shard reading names
now, the same identity the reservation ledger already used.

**A rebuild says which of its six stages it is on, what each one got through,
and how much is left.** A run reported one pair of counters and one
percentage, and both only ever meant "lineage edges scanned during EXTRACT" —
so past the halfway mark the bar moved with its denominator nowhere on the
page. Every stage already computed that denominator and folded it into the
percentage; it is kept now, in the stage's own units (lineage edges, scan
ranges, aggregated edges). Two stretches of a run had no stage at all: the
indexes, the identity stamp and the fingerprint before the pipeline's first
checkpoint, and the fingerprint and state rows after its last — minutes at
each end of a large graph, during which the row said nothing. Both are stages
now. The run keeps an ordered ledger of all six in `run_stats.steps` — state,
duration across every visit, how many times it was entered, what it is
waiting for — so the same record is the live view and the run's history. A
retry backoff, a quiesce park and a failover park say they are waiting and
what for, instead of reading like a hang. A failed or cancelled run keeps its
ledger: it names the stage the run died in. The stepper in Job History is
unchanged in shape — each segment now fills with its own stage's progress,
carries its duration while the run is still going, and explains what the
stage does; `est. finish` projects from the previous run's ledger, the two
new stages included.

**A rebuild never writes through a fork, and holds for the replicas it started with.**
Before every write batch the pipeline reads the node it writes to — RSS, BGSAVE and
AOF-rewrite state, attached and resyncing replicas, the furthest replica's lag, what
replication holds, and the container limit the pod is killed at — and holds, heartbeating,
while the node is outside the envelope a rebuild may write inside: a fork in flight, fewer
replicas than the run started with, a replica further behind than a quarter of the limit
the master drops it at, or RSS past what the container could survive a fork at. Each hold
is bounded (`AGGREGATION_HOLD_MAX_SECS`, 30 minutes); past it the run stops with its
checkpoint intact and a message that names the node and what it was doing. The write
budget counts the container too, and the deployment guide's sizing rule now counts
replication buffers. The run record keeps every hold by reason, and the run settings panel
says so.

**One dead shard no longer opens the circuit breaker for every other shard.**
The breaker is per provider, and on a cluster a provider is every shard, so an
error counted while one shard was being replaced refused every graph on the
healthy ones too. A refused connection to a cluster node was already reported as
a logical failover for that reason; the branch where the reconnect itself failed
still raised the raw error and counted it. It reports a failover now — unless
the reconnect failed on credentials, which is a real provider fault and belongs
to the breaker.

**The graph store stops forking on its own schedule, and a replica frees in
the background.** Three of the four steps in the incident were settings the
pipeline's governor cannot reach. The hourly `save 3600 1` forked every master
every hour whatever else it was doing, for an RDB that is a floor rather than a
recovery path — it is six-hourly now, which the documented reasons for keeping
it (a missing appendonlydir, an engine upgrade) are entirely indifferent to.
`auto-aof-rewrite-min-size` stops a small AOF being rewritten for nothing; the
rewrite percentage stays at its default deliberately, because lowering it shortens
replay only in proportion and buys that by forking more often. And
`replica-lazy-flush` means a replica following a promotion or a full resync frees
what it held in the background rather than on its main thread: doing that
synchronously on 13 GB is minutes of answering nothing, which is how a replica
that was merely catching up failed its health probe and was restarted, turning
one node's trouble into two. A guard test parses the manifests, including all
three duplicated shard blocks.

**An empty rollup answer is an answer, and a refused one says so.** Two more
reasons the aggregated cache could not hold. An answer with no aggregated edges
took the 5-second negative TTL, and on a container canvas most requests are
exactly that — the fan-out asks about chunks of containers, most of which have
no lineage between them — so most rollup reads were recomputed every five
seconds. The aggregated endpoint is the one with a dedicated invalidation choke
point that fires on every event rewriting the layer, so an empty answer there
cannot go stale unnoticed and now keeps the full TTL; the outage mirror still
excludes it, because "no lineage" as a fallback is indistinguishable from real
data. And an answer larger than `GRAPH_CACHE_MAX_PAYLOAD_BYTES` is computed and
never stored, which made every repeat miss with nothing to point at — it is
counted as `too_large` now, beside its own miss and outside the ratio, and shown
in Admin → Graph store.

**A graph that cannot be fingerprinted is no longer treated as one that
changed.** `compute_graph_fingerprint` returns an empty string when the fast
label/relation counters cannot answer for a graph and the fallback scan fails or
runs past its five-second budget. That empty string compared unequal to
everything, so on any graph too large to scan in five seconds every automatic
check asserted a change: the scope-wide read generation was bumped each time, so
no cached read of that source could survive to be hit — an aggregated-lineage
cache hit ratio pinned at 0% is exactly what that looks like — and a rebuild was
queued, which made the next probe slower still. Unknown is now its own answer:
the automatic origins do nothing with it, a caller who watched the write
(external loader, API signal, forced refresh) still converges, and a failed
post-run probe no longer overwrites the stored fingerprint with an empty one,
which used to poison the gate permanently.

**Densely connected graphs aggregate, and full detail is never truncated.**
Half a million lineage edges over a few thousand containers used to be the
pathological case, for three reasons that were not about the graph store. A
leaf's ancestor closure was evicted from the memo the moment it was computed,
so an endpoint shared by ten thousand edges had its ancestry walked ten thousand
times; closures and container rep-sets are now kept, bounded, and the walk is
paid once per node. Forced full detail with no measured cell ratio read every
lineage edge a second time for an estimate it was not allowed to act on; the
count now happens during the real extract scan, so the source still calibrates
and the store is read once. And `maxCubeEdges` — an 8M cell count chosen before
any of the measurement existed — was what actually decided whether a graph got
full detail; it now defaults to its bound and does not bind, while Auto stores
the full cube for as long as the write budget says the shard can hold it and the
apply projection (estimated cells over the rate this source measured last run)
says the job can finish writing it. Only Auto ever degrades, and only to the
depth-diagonal with the rest served on demand: forced full detail stores every
ancestor combination at any depth and any size, and a cube too large for one
wall clock converges across runs from its checkpoint rather than being
truncated. The run says so up front, with the projected hours and the three ways
to make it one run.

**The pacing ratio became a ceiling, not a fixed cost.** A rebuild that idles
half the time on a node with no fork in flight, every replica attached and in
sync, and a quarter of its container free is not protecting anyone — it is
just slow, and a rebuild that never finishes protects nobody. The governor now
reads the node before every batch anyway, so that reading picks where between
`writePacingMinRatio` (0.25) and `writePacingRatio` (1.0) the pause sits.
Starving readers still override both, the batch size — the stall a reader
actually waits for — is unchanged, and a node that is working still gets the
full configured pause.

**Steady load: smaller, settled write batches, tunable and visible.** A write batch holds
the graph's write lock from its first change to its end, so one batch is the longest stall
every reader of that graph sees. The batch ceiling (`writeBatchMax`, 500 rows) and the batch
target (`writeBatchTargetS`, 1.0 s — the sizer halves a batch that ran longer and grows one
that stays well under) are knobs, fleet-wide, per job and live on a running job ("Smaller
batches" halves the ceiling); a batch is settled — the node read, the query returned, the
replicas acknowledged — before the next; the pause after it never drops below
`writeMinGapMs` (100 ms); and short of a hold the run eases, halving the ceiling and doubling
the pause while the node nears a hold line. A running job shows a *Steady load* line — batch
rows, seconds per batch, the pause, the rolling duty cycle and rate, whether it is holding
or eased and why, the replicas' lag and the node's measured headroom — and the run record
keeps the batch figures. `docs/CONCURRENCY_TUNING.md` §6 is the load model behind it.

**One card per graph store, named by the providers that use it.** Grouping is
settled by asking the nodes, not by comparing connection settings: two provider rows can list
disjoint seeds of one cluster, or name one node by its service name and by its address, and
overlapping cluster node ids — or, off a cluster, the same Redis run id — mean one store. They
fold onto one card, which says how many rows point at it, and the fleet totals count the store
once instead of once per row. The graphs stay attributed per provider through the fold, where
the second row's sources previously read as orphans nobody claimed. And there is no default graph store: a data
source's provider is required, so every graph the page accounts for belongs to a provider's
store, and the connection named by `FALKORDB_HOST` is no longer swept, counted into the fleet
totals, or presented as a store an operator has no way to act on.

**The replication picture, drawn.** Opening a graph store now lands on a Replication view:
every master it owns on a tile coloured by its health — slot range, memory against its ceiling,
room left for rollups — with its replicas on a line beneath it, each naming the master it
follows, its link status and how far behind it is. A master with no replica standing behind it
says so, because that is the shard that cannot be promoted out of trouble; a master that is not
answering says its replicas are carrying the reads. The shard and node views are one click away,
and every surface that lists a replica — the shard cards, the flat node table — now names the
master it follows rather than leaving the pairing to the order of the rows.

**Admin → Graph store: every node of every graph store, and what lives on it.** On a
nine-node cluster the app showed three. The Infrastructure probe counted masters from the
environment's own topology and the capacity card read only the nodes that owned an aggregated
graph, so every replica was absent — and a node missing from a list is indistinguishable from a
node that does not exist. The new page reads one snapshot of the whole fleet: masters and
replicas with their memory, health, uptime and limits; slot coverage with the missing ranges
named; how memory and graphs are distributed across shards; replication as it actually is
(replicas online, worst lag, full resyncs) with each finding written as a sentence carrying its
fix; and every graph on each shard with the data source that owns it, searchable. Deep links
focus a shard, open a node's limits, or switch to a flat all-nodes view; a "How to read this
page" glossary defines every term on it. A guide (*The Graph Store: Shards, Replicas &
Placement*) is one click away.

**Where a data source lives, on the data source.** Its profile now says which node holds its
graph, which shard and slot, that node's health and memory, its replicas and their lag, and how
many other graphs share the shard — and, in dedicated projection mode, that the rollups have
their own graph key which can land on a different shard. Provider cards say what the connection
actually reaches (mode, master shards, replicas, nodes up, slot coverage) and list every node
when expanded. Job history rows carry a shard chip, from one batched call per page.

**A rebuild never writes faster than its replicas can absorb.** After every rollup batch the
pipeline asks the master how many replicas have acknowledged it. Acknowledged, and the wait
joins the write's latency so a replica-bound shard paces itself like a slow master; not
acknowledged, and the run holds — heartbeating, re-reading replication state, retrying — until
they catch up, releasable live by setting replica acknowledgement to 0. This exists because
FalkorDB replicates a write below its effects threshold by RE-RUNNING the query on every
replica, on the replica's main thread and with no timeout: a large rebuild could drive replicas
past their health probes, get them restarted, and take the shard with them. The run also warns
at the start when a master has replicas and an effects threshold above 0, which is the setting
that decides this.

**Read-only queries are served by a shard's in-sync replicas.** The master took every write
AND answered every read, so on a cluster with two replicas per shard two thirds of the hardware
sat idle while one master's query threads were the bottleneck for everyone opening a canvas.
Reads are now offered to a replica under four gates, any of which sends the query to the master
instead: the provider allows it (*Read queries* in its connection settings, default on), the
replica is online and owes the replication stream no more than 8 MiB, this process has not
written to that graph recently, and the replica has not just failed a read. Lag is measured in
bytes and never in the `lag` seconds `INFO` reports — a replica acknowledges the stream about
once a second whatever it has actually applied, so those seconds sit near zero for one that is
a gigabyte behind. A rebuild reads only from the master for its whole run, because it reads
back what it has just written. A replica that refuses a read for a reason of its own — a
connection fault, a `MOVED`, a dataset still loading — sends the same read to the master once;
a query the store refused for its size is raised as it stands, since running it again on the
master would fail the same way and double the load the routing exists to shed. Each provider's
topology line says what share of its reads replicas actually answered.

**Reads outlive a master.** The lag gate asks the master how far behind its replicas are, so a
master that could not answer produced an empty reading, no replica qualified, and every read was
sent to the node that had just failed — while its replicas held the only copies of the graph.
Three gates pointed the same way, and all three now yield: the lag reading falls back to the
replicas the master vouched for when it last spoke; the failing-over memo, a verdict about the
master, no longer fast-fails a read already addressed to a replica; and the settle window that
pins a freshly written graph to its master gives way when that master is the node that went
away. What comes back may be a little behind, and what would otherwise come back is nothing.
Rebuilds are untouched — they pin themselves to the master for the whole run.

**A node restarting is a pause, not an outage.** A refused connection inside a rebuild is now a
wait: the run heartbeats, re-resolves the owner (finding the promoted replica), and retries the
same work at the same width from the same checkpoint, for up to fifteen minutes per outage —
each one measured from when it began, so a rebuild running for hours rides out one rolling
restart after another. If it does give
up, the failure names the node, how long it waited, and what to check — where the circuit
breaker's "Circuit open; will probe downstream again in ~28s" used to overwrite it. For readers,
a node being replaced is its own signal that never opens the breaker: reads fail fast with a
three-second retry hint, the canvas keeps its last answer behind a *Reconnecting to the graph
store* line and retries itself, and the node's restart is recorded as evidence on the run.

**Rebuilds that always complete under the graph store's per-query limits.** A rebuild that
meets the store's per-query memory ceiling (`QUERY_MEM_CAPACITY`) or a per-query timeout no
longer fails — it goes slower until every query fits: the first refusal of a run drops read
concurrency to 1; the reconcile scan (the pipeline's widest projection) switches to a keys-only
two-pass strategy; scans halve down to a scan floor that now defaults to **one row**, re-growing
after sustained successes and never straight back into a width that failed; write and delete
batches halve the same way; a narrowest scan that keeps timing out is retried with backoff and
heartbeats before the run reports the store as unreachable and keeps its checkpoint. The only
terminal outcome is a single row larger than the ceiling, and its message names the scan, the
row and the ceiling. What a rebuild learned is remembered per source and seeds the next rebuild
of that source (never wider than its settings; *Ignore last run* opts out).

**Every run shows what it ran with, and what it adapted to.** Job History's stat grid gains a
*Settings* cell — the profile the run matches, or *Custom* — with a *Run settings* disclosure:
every knob with where its value came from (*Job override*, *Fleet default*, *Learned from last
run*, *Environment*), including the stall window and wall clock, and plain sentences for what
the pressure ladder changed; written at the first checkpoint, so a failed or cancelled run has
it too, and read from the live stream while a job runs. A running row shows an amber *Going
slower to fit the graph store* state; the Freshness badge reads *narrowing*.

**Every time limit is a knob.** *Time limits* in the Defaults dialog and Advanced tuning: scan
timeout and write timeout per query (the graph store's own `TIMEOUT_MAX` caps them, and the
editors say so), the stall window as a fleet default that machine-queued rebuilds now honour,
and the wall clock (never below the stall window). Bounds lifted to seven days. Plus a **Gentle**
profile in the re-trigger dialog — narrow scans, serial reads, generous pacing, a longer scan
timeout — pre-selected, with the reason, after a per-query memory or timeout failure; the canvas
banner offers the same retry. The capacity card shows each node's per-query limit.

**More time for a job that is still going — one, or all of them.** A pending or running job's
stall window, wall clock and per-query timeouts can be raised without cancelling it:
`PATCH /admin/data-sources/{id}/aggregation-jobs/{job}/limits` (the same gate as cancel and
resume; the actor is always the authenticated user), an *Adjust this run* control in the
running row — what the job is running under, what is left of it, one-click +1/+3/+6/+12 h,
a wall-clock doubling, the per-query budgets, and who raised what — an *Extend all by +3 h*
strip when several jobs are running, and *Give it more time* on the canvas banner. The worker
re-reads the row every thirty seconds through a fresh session; per-query budgets apply to the
next query. The history lives on the job row, shown in Job History.

**Go gentler on a job that is still going.** The same `PATCH …/limits` now takes the scan shape:
a pacing ratio (from the next write; 0 = no pacing), a cap on read concurrency (from the next
wave) and a cap on the scan width (from the next scan — a ceiling the pressure ladder may still
narrow below on its own), plus `reset` to clear live values back to the job's settings. The
worker's watchdog re-reads them with the time limits every thirty seconds — a failed read changes
nothing, and an absent key clears — and the pipeline reads them per write, wave and scan. *Adjust
this run* in Job History gains a **Go gentler** group — the shape in force, *Pace ×2*, *Pace ×4*,
*Serial reads*, *Halve scans*, *Back to settings* — and the run's record and the live row show
*Changed while running*.

**The canvas narrows its reads instead of dropping them.** The aggregated-edge read — the
canvas's rollup reads, on-demand pair synthesis and the raw mirror — gets the same treatment as
a rebuild's scans under the store's per-query limits: a refused page is halved and re-read from
the same keyset position down to a floor (`AGGREGATED_EDGE_PAGE_FLOOR`, 500 rows), a refused URN
batch is split in halves down to a single URN, a floor-width timeout is retried once, briefly. A
read that completes after narrowing is a complete answer. What is still refused at the narrowest
page or batch is lost and SAID: `staleReason` `query_memory` or `timeout`, with a `degradedDetail`
(kind, how far it narrowed, the node and its ceiling) on the result, the canvas bootstrap and
expand freshness; the canvas shows *The graph store refused part of this read at its per-query
memory limit — showing what it could read after narrowing* with the way to the node's limits for
a system administrator, in place of the generic truncation advice, and never asks the projector
about it. One pressure classifier now serves both ladders.

**The rebuild worker flushes on real memory pressure.** The pipeline samples the worker's RSS
against its cgroup memory limit (at most once a second, from the merge loops) and flushes its
accumulator early — the same exact-weight flush the pair cap triggers — when RSS crosses
`AGGREGATION_FLUSH_MEM_PCT` (60%) of the limit with at least `AGGREGATION_FLUSH_MIN_PAIRS`
pending; the extract phase's base map rolls up early under the same pressure. Fail-open when
either reading is unknown (the pair cap still bounds memory). *Memory flush* is a fleet knob in
the Defaults dialog; a run that flushed on memory says so in its record and on the live row
(*Flushed 3× on worker memory (peak 2.9 GB of 4.0 GB)*). The readers moved to
`providers/process_memory.py` (`MemoryGauge`); the fleet's claim deferral shares them.

**Two rebuilds cannot both pass on the same headroom.** A rebuild that passes a budget check
now enters what it still has to write in its node's reservation ledger (on the job-bus Redis,
beside the write lease), and every other rebuild's budget takes that off the node's free
memory as if it were already in use — the whole growth before the apply, one wave for an
overflow flush, the remainder at each mid-apply recheck, released with the lease. The
capacity card, a source's Capacity block, Infrastructure's memory headroom and the Defaults
dialog's what-if all show *held by N running rebuilds* and subtract it; a refusal names it. The
ledger fails open like the rest of admission: without the bus, the node is measured alone.

**Auto's cube ceiling and the estimate margin are fleet knobs.** Both sit in the Defaults
dialog's Capacity group, resolved like every other knob (stored Defaults over the environment,
clamped to the pipeline's bounds, labelled by source in the capacity API) and recorded in every
run's settings. The run warns when the cube ceiling sits above an explicit edge ceiling. Only
the apply's re-measure interval remains the deployment's.

**The graph store's own limits, from the UI.** `TIMEOUT_MAX` and `QUERY_MEM_CAPACITY` no longer
live only in the deployment. Infrastructure → Memory headroom shows each node's per-query memory
ceiling, query time cap and thread count (read with the capacity sweep), and system administrators
get *Adjust graph store limits*: the node is read fresh; the change is checked — a cap never below
the node's `TIMEOUT_DEFAULT`, raising the ceiling needs the container memory limit and is refused
with the shortfall when the deployment guide's sizing formula says the container cannot back it,
`0` refused, lowering needs nothing; set with `GRAPH.CONFIG SET` on the node or every primary; read
back, verified, and logged with the actor (`PATCH /admin/graph-store/{endpoint}/limits`). The
dialog hands over the `FALKORDB_ARGS` fragment that makes a runtime change permanent. The
application now clamps per-query timeouts to the cap it reads from each node — the write budget
and the capacity sweep teach every provider — with `FALKORDB_SERVER_TIMEOUT_MAX_MS` as the
fallback until a node has been read (the socket timeout is floored above the knobs' maximum), so
a raised cap reaches the next query without a restart; the editors' timeout notes show the cap
read from the store; a failed source's guidance and the Gentle pre-selection link straight to the
node's limits. `FALKORDB_CONTAINER_MEMORY_BYTES` (optional) prefills the container field;
`AGGREGATION_SLOT_STALE_SECS` defaults to 660 so a write allowed a raised cap keeps its slot.

**Rollup capacity you can see, and every limit you can set.** Ingestion → Freshness gains a
*Graph store capacity* card: one row per shard with a meter of memory in use, the fleet reserve
marked on it, what is free after that reserve, how many more rollup edges that is, and the
sources whose rollups live there — each a way into its drawer. A shard the budget cannot govern
says why and which rule applies instead; a *would not fit* count filters the table to the
sources whose last rebuild was refused. A source's drawer gains a *Capacity* block (footprint,
shard headroom, last decision, and a pre-flight for Full detail versus Auto) and a per-source
**Rollup storage** control in ③ Act — the control the "would not fit" guidance always named —
settable before a large source's first build and honoured by automation and manual rebuilds
alike. The re-trigger dialog answers whether *this* run would fit before it is queued,
re-deciding as the form changes. Behind all of it: `GET /admin/aggregation/capacity` and
`GET /admin/data-sources/{id}/capacity`, the write budget's own reading and arithmetic
assembled for people, one `INFO` per shard, under a deadline, never raising.

**A Defaults dialog on the house shell.** Every tuning knob in one place, grouped (Capacity,
Reading, Writing, Rollup storage), each value labelled *Set here* or *Environment default*
from the server's live env defaults (`envTuningDefaults` on the settings GET, so the editors'
placeholders can no longer drift from the deployment), a Reset that sends the explicit null the
merging server needs, a dirty guard, and a live what-if: as the reserve or bytes per edge is
edited, the dialog restates how many more rollup edges each measured shard would take, before
Save. Reachable from the workspace dashboard and from the capacity card.

**The apply re-measures the shard.** Every `AGGREGATION_BUDGET_RECHECK_EDGES` (1,000,000)
first-touch edges written, a rebuild re-reads the shard that owns its graph and refuses, with
the numbers, when the remainder would not fit — after the chunk's checkpoint, so it can be
resumed from its cursor once memory is freed, and never as the write that fills a shard shared
with another graph. `run_stats.budget_rechecks` says it happened.

**An operator guide, in the app.** *Rollup Capacity & Large Graphs* under For Administrators,
linked from every new control; the automatic-reconciliation and external-change-notification
feature docs are registered in the docs viewer for the first time, so the ordered "graph too
big" runbook is finally reachable from the product.

**A top-level Analytics section at `/analytics`.** Six tabs — Overview, Growth,
Engagement, Content, Health, Workspaces — under one range control (7d/14d/30d/90d/6m/1y
or any custom range) that every chart, figure and table on the page re-renders against,
so the numbers always agree with each other. Every number carries a definition saying
what it counts, how it is computed, and what to do if it moves.

**The product's own value moments are now instrumented.** Seven new product events —
`lineage.trace`, `lineage.trace_empty`, `graph.search`, `graph.search_miss`,
`graph.export`, `version.published`, `ontology.published`. The `_empty`/`_miss` variants
are separate event *types*, not payload flags, so "how often did someone ask the core
question and get nothing back?" stays a `GROUP BY` on an existing index rather than a
payload scan. Activation is now scored on tracing lineage rather than on creating a
view: authoring is a later, heavier commitment, and scoring activation on it measured
investment rather than value.

**Usage figures on the content itself.** The view page now shows opens, distinct viewers
and a trend beside the view's name. `GET /insights/views` is deliberately not under
`/admin` and not analytics-gated — it returns counts and dates with no identities, scoped
by the same `readable_views_clause` the catalogue lists with, in three queries whatever
the batch size. Ids the caller cannot read come back absent rather than refused, which is
also what a non-existent id gets.

**Server-computed narrative insights** above the Overview charts, ranked by significance.
Every rule is a pure function of the finished summary document — so an insight can never
contradict the chart beneath it — and every rule is guarded, so a young install gets
silence rather than five findings manufactured from three users.

**A first-run panel** on new deployments, in place of six empty charts and four zero
tiles, linking the steps that fix it and gating each on whether this reader can take it.

**A custom range calendar** — two months side by side, Monday-first, UTC, with named
periods (this/last month, this/last quarter) and full keyboard navigation, replacing two
`<input type="date">` boxes that could not show the shape of a range.

**A visual harness** — `npm run harness:analytics` — rendering the real components against
one fixture per privacy posture. The postures cannot be checked by hand: seeing the strict
view needs a second account with no workspace bindings and two flags set a particular way.

**`system:analytics:read`**, seeded on `super_admin`, `org_admin` and `org_auditor`.
Analytics had been piggybacking on `system:audit:read` — "read the platform audit log" —
so growth dashboards came bundled with every login and RBAC mutation.

**Four feature flags in a new Analytics category:** `analyticsPrivacyMode` (strict /
internal / full, default `internal`), `analyticsPublicEnabled` (off), `analyticsWorkspaceVisibility`
(off), `analyticsShowEmailAddresses` (off). See **Upgrading**.

**Retention for `product_events`.** A daily sweep on the scheduler-owner role keeps 400
days (`PRODUCT_EVENT_RETENTION_DAYS`, clamped to ≥ 365 so a year-long chart cannot be made
to lie). The table had no horizon because its contents used to be rare; it now takes a row
per view open, lineage trace and graph search.

**The cache tells you what it is absorbing, per view and per source.** Admin → Graph store
now shows the hit ratio for each cached endpoint over the last two hours, named by what the
user did rather than by its route, with a control to rebuild a source's cached views — one
view or all of them. The ratio is `hit / (hit + miss + stale)`: a stale serve kept someone
moving but the provider could not answer, so folding it in would make an outage read as a
cache win, and a bypass (endpoint disabled, or Redis unreachable) is not a cache outcome at
all and must not dilute the denominator. Counters are five-minute buckets written
fire-and-forget on the coordination role — telemetry may never delay or fail a request.

### Changed

**Graph indexes are declared in one place, with the query that justifies each one.**
`index_policy.py` already owned which node labels and properties get indexed; it now owns the
`:AGGREGATED` edge indexes too, and every entry carries the query shape that ENTERS through it.
The provider and the materializer read that one list — they used to keep two copies, three of
whose entries duplicated each other. An index that cannot name a query it serves does not
belong in the list, and tests enforce both halves of that: no declared index may be
single-column on a property only ever queried as a pair, and every declared index must name
its entry query. "The DDL was accepted" was mistaken for "the planner uses it" once already,
and that is exactly how the retired four came to exist.


**The capacity view is built on one reading of the whole graph store**, so it stopped
churning. It used to resolve a provider per source and ask it who owned each graph, which meant
a node appeared only if some source's provider could be built and dialled inside a deadline,
every failure was cached wholesale, and rows re-sorted by live utilisation. Placement is now
arithmetic over the topology snapshot: every master is a row whether or not anything sits on it,
a node that could not be read is a row with the reason, "cannot govern" is told apart from
"unreachable", the order never moves, and a failed refresh keeps the figures on screen with a
note instead of blanking the card. `AGGREGATION_CAPACITY_DEADLINE_S` is gone with the sweep, and
both capacity routes are served in-process in every mode.

**A graph store node's limits are adjusted from Admin → Graph store**, which is where the node
is looked at. Any node can be targeted — including one holding no rollups yet, and every node of
an instance at once, so a promoted replica already carries the change. The Infrastructure page
still answers its old `?limits=` deep link. The dialog gains the **effects threshold**, the
setting that decides whether replicas apply a change log or re-run every write.

**The container sizing rule now counts replication, and the production manifests are sized by
it.** The rule had three terms — dataset, query memory, overhead — and the replication buffers
were charged to the same container without appearing in it. Raising those buffers (below) is a
memory decision, and the pairing that looked right without them (32 GiB with a 1.5 GiB per-query
ceiling, 52.7 GiB) needs **57.7 GiB** with them, over the 56 GiB limit. The shipped values are
now 32 GiB and a 1 GiB ceiling: **53.8 GiB**, with the whole table in the manifest comment and
the guide. For scale, the pairing before any of this (40 GiB and 2 GiB) needed 66.6 GiB, so a
shard under load could be OOM-killed while every figure inside Redis looked healthy. Note the
in-app *Adjust limits* guard computes dataset + query memory + overhead only: on a master with
replicas, subtract the replication terms from the container figure you give it. Also: `EFFECTS_THRESHOLD 0` and `OMP_THREAD_COUNT 1` on every
FalkorDB deployment, a 1 GB replication backlog and 2 GB replica output buffers (256 MB overflows
in seconds under a rebuild and forces a full resync), `repl-timeout 300`,
`cluster-node-timeout 15000`, and a liveness probe that allows 10s × 6 rather than 3s × 3 — a
node busy applying replication is not a dead process. **Check what each shard currently holds
before applying the `maxmemory` change.**

**Memory headroom on the Infrastructure page shows every measurable node, always**, with
the rollup reserve marked and what still fits at the fleet bytes-per-edge. It used to appear
only once a node was 85% full — after the one number that decides whether a rebuild fits had
already stopped mattering.

**The per-job Advanced tuning form and the fleet Defaults share one knob catalogue.** A knob is
described once; an empty per-job field says which value it inherits and from where. The
onboarding wizard's tuning step now shows the Rollup storage the fleet actually resolves instead
of assuming Full detail.

**The aggregation write budget measures the graph store instead of counting to a
number.** "Writing this would risk exhausting the FalkorDB instance's memory" was a static
edge cap (25M, hard-bounded at 50M) that never read the instance, so adding memory to every
shard changed nothing — and every UI preset pinned that cap onto the job. A rebuild now reads
`INFO memory` on the one shard that owns the graph before it writes, allows the write while
the *new* edges fit under a reserve (`AGGREGATION_SHARD_RESERVE_PCT`, 20%), and refuses with
the whole record — the shard, the edges and bytes needed, what was free of what `maxmemory`,
the shortfall, what governed, and the ways out — as a new *Would not fit* failure category
with its own guidance. Forced Full detail is checked on the up-front estimate, so a cube that
cannot fit is refused with nothing computed and nothing written; the exact count is re-checked
after compute and before every overflow wave. Bytes-per-edge is calibrated per graph from each
fresh rebuild's own before/after usage (recorded on the source's state row) and a planning
figure (512 B) until then. Operators set the limits in Defaults or per job: *Shard memory
reserve*, *Bytes per rollup edge*, and an optional *Edge ceiling* (`maxMaterializedEdges`, bound
lifted to 500M) layered over the measurement. Where the shard cannot be measured — no
`maxmemory`, or the read failed — the static cap governs as before, and the message says so.
`run_stats.write_budget` records the decision on every successful run.

**Analytics now follows the app's permission model instead of re-deciding it.** It was
*stricter* than the product it reports on in four places — ignoring `system:org-viewer`,
hiding `enterprise`-visibility view names, denying a creator reach to their own work, and
withholding email addresses that `GET /views/{id}` has always returned. Being over-cautious
is not the harmless direction to be wrong in: a dashboard that hides what the rest of the
app shows teaches people its numbers are unreliable.

**Analytics documents are cached once per window and redacted per reader.** The cache key
was a fingerprint of the caller's visible workspaces, so readers with different access never
shared an entry — a few hundred concurrent users meant a few hundred full recomputations per
TTL, and the cache worked hardest exactly when it needed to help most. The audience was in the
key because the *redacted* document was in the value; the unredacted one is now cached and
`_serve` is the only way anything leaves it, deep-copying before applying a redactor.

**The standard windows are precomputed off the read path.** A warmer on the scheduler-owner
role recomputes the six presets every 300 s (`ANALYTICS_WARM_INTERVAL_SECONDS`) with a TTL
three passes long. Purely an optimisation — a cold key, a custom range, a drill-in, or a
deployment with no scheduler role still works through read-through. Documents are minutes old
by design, so the header says so relatively with the exact instant on hover.

**Event counts are grouped in SQL instead of decoded in Python.** `product_events.subject_id`
denormalises what an event is *about* out of its JSON payload, indexed
`(event_type, subject_id, created_at)`. Measured on 200k opens across 2,000 views over 90
days: the full-window fold 1345 ms → 401 ms, and one view's usage 1345 ms → 2.4 ms. The
second number is what makes usage-on-the-content affordable at all.

**Comparison charts place both periods on one continuous time axis**, every bar on the date
it happened, with a dashed divider, a wash over the earlier half and in-plot captions naming
each. The previous period is a paired column that differs by texture (hatched), fill (outlined)
and tint — not opacity alone, which reads as "disabled" rather than "earlier" — and the
tooltip names the delta with an arrow, never a colour, since the chart does not know whether up
is good. The cost is stated rather than hidden: a 30-day window draws a 60-day axis.
`TimeSeriesChart` deliberately keeps index alignment; a ghost *line* is unambiguous as an
overlay, and it is a *bar* sitting on a date that invites the reader to trust the axis about it.

**Withheld content is locked and explained rather than removed.** A synthetic silhouette in
the real geometry, the heading and description kept for everyone, and a locked workspace row
that offers to request access — asking first, saying what is being requested and who will see
it, and taking a note. Frosted glass over the real thing was rejected as a security bug: CSS
blur is a paint effect and every value stays one view-source away.

**`reference` renders as "Context View" everywhere.** The mapping had been hand-written in
four places and Analytics was the fifth surface, rendering the raw enum; `lib/domainLabels.ts`
is now the single source. **"Active users"** is one name for one measure across Overview, the
drill-in, the KPI tile and the Engagement chart.

**The Workspaces tab opens with what the estate is made of** — existing vs visible, quiet,
unconnected, and two ordered distributions — rather than with a sortable table, which only
answers a question nobody arrives with. Locked rows collapse behind a summary; they still
exist, because the table has to keep agreeing with the totals above it.

**The default Overview window is 14 days** rather than 30 — long enough that a quiet Tuesday
does not swing the trend, short enough that "what changed" is still about now.

**A view is cached for an hour, because freshness here is an event and not a clock.**
`children`, `aggregated`, `top-level`, `layer-assignment` and both canvas endpoints move from
900 s to 3600 s. Every write bumps the scope's generation, which changes the cache key, which
invalidates instantly — so the TTL was never the freshness mechanism, only the backstop
against drift the platform cannot see. Fifteen minutes made an unchanged graph re-pay the
full provider cost four times an hour for identical bytes. The trace endpoints stay at 300 s:
they are cursor-shaped and cheap to recompute.

**One process in the fleet computes a cold key.** The in-process singleflight coalesced
callers inside one worker; the fleet runs twelve, so a cold view still meant twelve identical
computes arriving at one shard at the same moment — the moment it is least able to absorb
them. The pod-leaders now elect one of themselves through the bus with a single `SET NX` on
the cache role; the winner computes and the losers take its answer. Every part fails OPEN — no
bus, a dead leader, an expired wait all end in "compute it yourself", which is exactly the
prior behaviour. Deliberately on the cache role and not the coordination role: losing this key
costs one duplicate compute, which is the definition of cache-role state.
(`GRAPH_CACHE_CROSS_PROCESS_SINGLEFLIGHT`, `GRAPH_CACHE_LEADER_TTL_S`,
`GRAPH_CACHE_LEADER_WAIT_S`.)

**An expiry with no write since it is served from the mirror, not recomputed.** The
last-known-good snapshot is now stamped with the generation it was taken at, and a miss asks
for it at the *current* generation. A match means nothing has been written since, so a
recompute would return identical bytes — it is promoted back under the primary key and served
with no provider work at all. No match means a rebuild has landed, and it declines: serving it
there would show users the pre-rebuild graph at exactly the moment they asked for the new one.
Promoting never rewrites the mirror, so no answer can outlive `GRAPH_CACHE_LKG_TTL_S` from
when it was actually computed, however many times it is promoted — that is the bound on drift
nobody signalled. Mirrors written before the stamp existed have no generation to compare and
are never promoted; they remain the outage fallback, where an out-of-date snapshot still beats
an error. (`GRAPH_CACHE_PROMOTE_UNCHANGED`.)

**The replica read-settle window is 10 seconds, down from 30.** It is a backstop behind
`_replicas_in_step`, which measures the bytes a replica still owes the stream — a real
freshness check. What the window has to cover is that check's own staleness, and the verdict
is cached for five seconds, so the floor is one sample period and ten is two. Thirty was six,
chosen before the in-step check existed to back it up, and this is the gate that decides
whether the replicas do any work at all: every process that wrote to a graph sent ALL its
reads of that graph to the master for the window's duration, so on an edit-heavy workload it
quietly erased most of the read capacity the replicas exist to provide.

### Fixed

- **The bigger the graph, the more completely it switched its own cache off.** A result was
  read as degraded — and so given the 5-second negative TTL instead of the full one — whenever
  it carried a `truncated` flag. But a cut the REQUEST determines (`max_nodes`, `degree_cap`,
  `orphan`) is a pure function of graph and request: every anchor it ships is whole and the
  cursor names exactly where the next page starts. That is THE answer to that request. So page
  one of every wide focus and every capped aggregate was re-read on a five-second cycle, on
  precisely the graphs where a read costs the most. Only a probe that gave up part way
  (`degraded_detail`, an unprobed frontier) is degraded now.

- **The urn→label cache was filled by a path that no longer ran.** It was populated only at
  warmup; the read side, where the misses actually happen, never wrote to it. Every read
  re-derived the label. Misses now schedule a warmup, and the cooldown is stamped BEFORE the
  task is created so a burst of misses coalesces into one warm rather than one per miss.
  (`FALKORDB_LABEL_WARMUP_COOLDOWN_S`.)

- **A shed leader stranded every request waiting on it.** Followers attach to an in-flight
  compute with `await asyncio.shield(existing)`, and shield means their own cancellation does
  not end that await — so a future nobody resolves leaves every one of them hanging until its
  request tier fires, 45 to 60 seconds later. Shedding is precisely when a key HAS followers,
  because a cold-cache stampede is what the gate sheds. The future is now resolved on every
  exception path before the raise.

- **...and then the fix for that became a stampede.** Resolving the future let followers fall
  through and compute their own copy — measured at nine computes for nine callers on one key.
  `ProviderBusy` and `ProviderLoading` are flow control, not a failure to retry: recomputing
  is exactly the load the shed refused. Followers now re-raise them and retry on their own
  `Retry-After`, as the client already knows how to do, while a leader that failed for a
  reason a retry might survive still lets them through.

- **The drift check scanned every graph three times a minute, and the scans outlived the
  caller.** The aggregation scheduler fingerprints every scheduled source on a 60-second sweep,
  and that fingerprint was three unbounded passes over the whole graph — labels with
  `displayName` samples, relationship types, and every node's tags. Each carried a 30-second
  server-side budget while the sweep waited 5 seconds, so past five seconds the sweep walked
  away and the node kept scanning for a result nobody would read. FalkorDB serves queries from
  a small fixed thread count; enough abandoned scans and it stops answering anything at all,
  which is what took whole environments down during aggregation. The digest reads only
  per-label node counts and per-type edge counts — it has never looked at a sample name or a
  tag — so it now reads them from FalkorDB's label/relation counters instead, measured at
  ~1.3 ms against ~514 ms of scanning on a 500k-node graph, falling back to the scan when the
  counters cannot be trusted. **The fingerprint value is unchanged**: both paths share one
  digest body, because a source fingerprinted by a scan yesterday is compared against one
  fingerprinted by the counters today. Where the scan still runs it is cached, and the
  caller's own wall clock is now a deadline shared by all three queries rather than an
  allowance granted to each.
- **A cold process can find a cluster whose masters have all moved.** Seeds are now tried
  last-seen-first: the nodes this process saw, then the nodes ANY process last saw (kept on the
  bus Redis — deliberately not the FalkorDB being described, which would be unreadable in
  exactly the outage it exists for), then the configured `startupNodes`. Role orders that list
  and never filters it, because any node answers `CLUSTER NODES` and a promoted replica is as
  good a seed as the master it replaced. A node that fails to answer is not forgotten — with
  static allocation the address survives its outage, so it sorts below the ones that spoke and
  returns to the front when it answers again. The memory is bounded and self-disarming: it is
  an optimisation, so an unreachable bus arms a cooldown rather than adding a connect timeout
  to every instance of every sweep.
- **The page now says whether the configured startup nodes still describe the cluster.** A
  provider's startup nodes are the masters as they were the day someone wrote the connection
  down, and masters move: a failover promotes a replica, and with it the address a cold client
  must dial. Nothing breaks while they drift — reads follow the cluster, and a sweep that has
  already seen it seeds from the nodes it found — so the drift was invisible. It matters in
  exactly one moment: a process starting COLD, which is every process after a deploy or an
  eviction. Some seeds drifted is a warning naming them and the masters to use instead; none
  of them still a master is critical, because that reading is surviving purely on memory and
  the next cold start would call a healthy cluster unreachable.
- **`/health/deps` reports the graph store's shape.** On-call had provider breaker states and
  nothing about which nodes of which cluster were answering. It now carries, per instance,
  nodes up over total, shard count, cluster state, slot coverage and the findings **by name** —
  "3 findings" sends someone to the page, and during an incident the page is one more thing to
  load. Strictly a read of the reading already in hand: zero I/O, and it never triggers a
  sweep, because dialling a store that IS the incident is the last thing wanted.
- **The pre-compute estimate refused graphs for aggregating well.** It sums, over every raw
  lineage edge, the product of its endpoints' ancestor-chain lengths — cells PRODUCED. The graph
  stores cells DISTINCT: the write is a `MERGE` on `aggKey`, so many raw edges between the same
  pair of containers collapse onto one cell and bump its weight. The two differ by roughly the
  mean weight, and aggregation exists to make that number large — so a graph compressing 50:1
  was estimated at fifty times its real size and refused before it started. A 700k-node graph
  estimated at 30M cells and failed in seconds; the truth was nearer 600k. An upper bound
  supports exactly one inference — *if it fits, the real thing fits* — and "it does not fit"
  says nothing at all. So a source with no measured ratio now proceeds, and the exact
  post-compute check (unchanged, and still refusing before a single write reaches the shard)
  decides. Each complete run records how many cells it actually stored per cell the bound
  counted; the next run corrects by it. The bound, the correction and the truth all ride on the
  run now — nothing compared the first to the last before, which is how an overshoot of fifty
  times stayed invisible. The same arithmetic also pushed Auto off full-cube mode onto the
  degraded depth-diagonal, so graphs were losing detail to it as well as failing.
- **Four `:AGGREGATED` edge indexes existed that no query could ever enter through.** A
  FalkorDB edge index is reachable only when the relationship is the plan's ENTRY POINT — an
  unanchored `MATCH ()-[r:T]->() WHERE r.p = $v`. Every `:AGGREGATED` read this product issues
  anchors a node first, and no query anywhere filters on `sourceLevel`, `targetLevel`,
  `sourceDepth` or `targetDepth` ALONE — every predicate on them is a pair. The four
  single-column indexes were added as a fallback "if the planner does not support composite
  edge indexes", but no fallback was ever implemented: the composite and both singles were
  created unconditionally, on every run, forever. They cost a document per aggregated edge
  three times over — resident memory, an update on every edge write, and a rebuild from
  scratch every time the graph is read back off disk, which is a large part of why restarting
  a node holding a multi-gigabyte graph takes as long as it does. The application no longer
  creates them, and `backend/scripts/cleanup_graph_indices.py` removes the ones already on a
  graph (dry run by default, cluster-aware, and it only ever touches the exact retired pairs).
- **A node loading its snapshot reported its whole shard's graphs as missing.** Kubernetes
  marks a FalkorDB pod NotReady while it replays its RDB into memory, which on a large shard
  is minutes. The node stays dialable and keeps gossiping — it answers PING, INFO and
  CLUSTER NODES — and refuses every `GRAPH.*` command with LOADING. The page read that empty
  graph list as the node's answer rather than as no answer, so every graph the catalogue
  expected on that shard flipped to "not on the node": a routine restart rendered as data
  loss, on the one page an operator opens to check. An unread inventory is now distinguished
  from an empty one, the shard says its list is the catalogue's word rather than the node's,
  and the node carries a "loading snapshot" state of its own. The same mistake through a wider
  door — a master that never answered at all — is fixed with it. A node that DOES answer "I
  hold none" is still believed, so a genuinely missing graph is still reported.
- **The index DDL was a per-run tax rather than a one-off.** `ensure_indices` issues
  `(5 + ontology types) × 5` node indices plus six `:AGGREGATED` edge indices — 131 statements
  for a twenty-type ontology, serially, on the write path — and it ran on every aggregation
  job, every skip, every ontology-cache miss and every provider connect. It ran *before* the
  write lease is taken and before the admission controller is attached, so none of the
  pipeline's pacing applied to any of it. Nothing in the product ever drops a graph index, so
  re-issuing the set could only ever be a no-op costing a parse, a plan and a write-path lock
  per statement, on a graph other people are reading. The set is now recorded per graph
  against a digest of its own statements: a changed ontology re-applies it, a partial failure
  is retried rather than remembered, and a marker store that is down means "do the work".
- **Index DDL for per-label URN indexes went around the guarded query path.** It used the raw
  client, so it carried no write semaphore, no quiesce gate and no server-side deadline —
  firing at a node the rest of the pipeline had already been told to back off from, and
  leaving abandoned statements running with nothing waiting on them.
- **A slow scan escaped the pressure ladder and restarted the run.** Every query goes out with
  a server `TIMEOUT` 500 ms under the client budget, so a slow scan is aborted by the store and
  arrives as its own *Query timed out* error — which the ladder, listening for the client
  deadline only, never saw. Both signals now enter the ladder.
- A rebuild that gave up after its own timeout retries was reported as *Job killed by
  watchdog*; it now says which scan timed out, at what width and budget, and that the job
  resumes from its checkpoint.
- Job History's error hint for a per-query memory failure told operators to lower the scan
  range width, which the rebuild already does by itself.
**Views opened onto "Graph service is unavailable" while FalkorDB was serving fine.**
A slow query was being read as a dead provider, at every layer. On the backend, a query
that ran past its per-operation deadline counted toward the provider's circuit breaker —
three of them opened it for 30s, every read then 503'd, `/health/providers` reported the
provider unhealthy and responses carried `X-Provider-Health: unreachable`. A server
error *reply* (a query over the per-query memory ceiling) counted the same way. The
request-path health PING (1.5s) and the background warmup probe (1.5s) each misread a
busy instance answering late as unreachable, and two such misses gated reads. On the
frontend, every failure that was not the literal warming signal — a 504, a 429 from the
backend shedding the view's own 20-request burst, a 502 during a deploy, a 401 from an
access token that had just expired, a client-side timeout on a slow link — became the
outage overlay, and any three 5xx or timeouts opened the client breaker so later reads
never left the browser. Only a page reload rebuilt it, which is why refreshing sometimes
"fixed" it.

Now a deadline miss is a `ProviderTimeout` (HTTP 504, code `PROVIDER_TIMEOUT`, with
`Retry-After`) that the breaker never counts; only connection-class failures open it.
Error replies are not counted either (a demoted-master `ReadOnlyError` still is). The
request-path probe is skipped for a provider real traffic reached in the last 10s, and a
timeout-class miss — there or in warmup — must persist before it gates. `/nodes/query`,
the canvas hot path, gets its own 20s budget instead of the generic 5s, a deadline miss
inside one URN bucket surfaces instead of silently dropping those entities, and a
request that finds every provider slot busy waits up to 2s for one before being shed.
The canvas has a third state, *slow* — "taking a little longer than usual", calm, still
retrying — and reaches *unavailable* only when the backend confirms the provider is
unreachable. Idempotent graph reads retry in place on 429/502/503/504 and timeouts
(honouring `Retry-After`), the client breaker counts only confirmed outages, the initial
load runs its node batches four at a time, and the schema pill says "Schema unavailable"
(those endpoints read Postgres, never the graph) and stays quiet for a session that is
merely being renewed.

**One unhealthy data source no longer takes the graph down for the others.** Every graph
request holds a database session across its outbound FalkorDB call, and that pool is per
process and shared by every data source. A source that is merely slow is deliberately never
gated — that is what stopped the false "graph is offline" — so its requests kept arriving
and each pinned a session for up to its 20s query budget. With five sources configured and
one slow, it filled every session on a worker, and requests for the four healthy sources
waited ten seconds for a session that never freed and failed with a generic "database is
temporarily unavailable". Admission now runs at the door, before a session is taken: each
source keeps a reserved share it is never refused, one source may burst into the shared
middle while the process is quiet, and nothing is admitted past a hard ceiling that sits
under the pool. The gap between the burst ceiling and the hard one is sized to hold four
neighbours' reserved shares, and all of it derives from the pool size rather than being
hard-coded. A shed request is a 429 the canvas retries in place.

Three more paths from one provider to the others are closed. A wedged `close()` used to
run unbounded on two serial paths — the warmup cycle's idle reap and the cross-process
invalidation listener — so one blackholed host stopped the warmup cycle, staled every
provider's verdict, and blocked every other provider's invalidation; it is now bounded.
Cache writes serialized whole payloads on the event loop twice per fill, once for the entry
and once for the last-known-good mirror, stalling every other data source's requests in
proportion to the largest response any one of them returned; they are now serialized once,
on a thread. The v2 graph dependency took a session from the pool that serves auth and
navigation, which would have been the worst version of the same bug the day that router was
mounted. On the frontend, a failed bulk stats read asserted zero entities for every
workspace — one unhealthy source could fail that single request for all of them — and every
unscoped enveloped fetch shared one circuit breaker, so three failures on a bulk endpoint
fast-failed unrelated ones. A failed refresh is now "we don't know", and unscoped calls are
keyed by endpoint.

Capacity for hundreds of concurrent users: FalkorDB runs eight query threads instead of
four, on eight CPUs and 14Gi (sized for the extra concurrent query memory), with a queue of
256 rather than 64; and the response cache now holds entries up to 4 MiB instead of 1 MiB,
so the largest views — the ones whose queries cost the most — are cached rather than
recomputed on every concurrent open.

**The graph's own capacity replies, the last path to the outage card, and jobs that
never yielded.** FalkorDB answers "Max pending queries exceeded" (its queue cap) and
"Query timed out" (its kill of one query at the deadline the provider sent) as ordinary
error replies; they surfaced as 500s that no client retries. The first is now a 429 with
`Retry-After`, the second a 504 `PROVIDER_TIMEOUT`, and both are retried in place. The
cache-envelope fetch path (data-source stats, the wizard's entity step, ontology helpers)
counted *any* 5xx toward the breaker it shares with the canvas's reads, so three 504s on a
slow afternoon fast-failed the view's next node query as "circuit open" — the one way the
new frontend could still say "Graph service is unavailable" over a graph that was merely
slow; it now counts only a confirmed outage. Aggregation writers paced themselves only on
their own write latency: the web tier now stamps a short-lived read-pressure key on the
job-bus Redis when FalkorDB starves an interactive read, and every write batch on that
endpoint runs at the gentler `AGGREGATION_READ_PRESSURE_PACING_RATIO` (4.0, about a fifth
of the write duty cycle) until it expires. An engine error thrown while a view loads —
`TypeError: Cannot read properties of undefined (reading 'startTime')` was the reported
one — is a fourth canvas state, *error*, named as such and logged with its stack, never an
outage. The children client budget rose to 45s (the server's worst case is 30s), the API
load-balancer timeout to 180s, and the load harness gained the canvas view-open scenario it
never had, with its URN discovery fixed (it sent a body the endpoint rejected).

**A retry no longer takes the data away.** A refresh of a view the user was reading
emptied the canvas and covered it with the state card until the retry succeeded; a load
whose batches partly failed rendered silently incomplete; a schema refetch that failed
unmounted a canvas whose ontology was fine. Now a canvas with data keeps it — interactive,
under a small pill that says what is being retried and how many entities are missing —
and the view schema gate keeps the last good schema mounted. See
`docs/RELEASE_NOTES_2026-09-09_graph-availability.md` for the risk register, rollout
order, the resilience counters on `/api/v1/health/deps`, and the rollback knobs.

**A backend stall could take the whole site down.** The frontend pod's readiness probe
proxied the backend's `/health` with a 3s timeout, so every frontend pod failed readiness
at once when the backend's event loop stalled, and the load balancer pulled all of them —
static shell included. `/readyz` is now nginx-local. The provider slot queue is capped
(`PROVIDER_SLOT_MAX_WAITERS`, 16) so the longer wait for a slot cannot pin the graph-read
DB pool under a burst.

**Opaque edge 504s and sporadic 502s.** The ingress and load-balancer timeouts (120s)
tied the backend's slowest tier, so the proxy's "upstream timed out" won the race
against the app's structured 504; both now sit at 180s like the pod nginx. The
middleware's 504 carries `code: REQUEST_TIMEOUT` and `Retry-After`. The backend's
keep-alive (2s) was shorter than the nginx upstream pool kept connections warm, so nginx
reused sockets the worker had closed; the worker now keeps them 75s and nginx expires
its pool at 30s.

**The Growth tab crashed against any server that had not deployed yet** —
`series.previous.buckets is not iterable`, an unguarded spread of a field the running backend
did not send. Analytics documents are precomputed into Redis and outlive the code that wrote
them, so *every* future field carries this hazard: the cache key now carries a schema version,
`comparedSeries` returns null unless the previous period has a date for every value, and the
shared chart primitive checks rather than throwing.

**Metric definitions never appeared.** `MetricInfo` positioned its panel absolutely inside the
tile, and every anchor sits in a `KpiCard` with `overflow-hidden` — so every definition was
clipped to its tile and the affordance did nothing. Now portalled, viewport-clamped, flipped
when there is no room, and following scroll and resize.

**A previous-period tick was drawn at every bucket, including zeros**, landing on the axis
where consecutive ones merged into a rule that read as a plotted series — a sparse window
looked like a field of floating dashes with one real bar among them. A chart also no longer
calls itself empty when only the *current* window is flat.

**The `views-not-opened` insight was invisible to everyone it was for.** `redact_summary`
fails closed, which is right, but silently — an unclassified rule is simply dropped, no error,
no red test. A test now cross-checks every key any rule can emit against all three allow-lists
in both directions, scanning the source rather than running the rules.

Plus: an all-zero trend no longer draws a sparkline (a flat rule with an end dot reads as
"steady at some level"); the sorted-column meter no longer shades a whole row; future days in
the calendar no longer render louder than pickable ones (an alpha modifier on a bare `var()`
token compiles to a colour the browser drops); a `useId` pattern id no longer begins with a
colon, which an XML name may not and a browser may refuse to dereference.

### Security

**A redacted document was still shipping user ids.** `createdBy` was added to popular-view
rows so the redactor could honour a creator's reach to their own work, and both branches of
`_redact_view_row` then spread `**row` — so every redacted view carried its author's user id
to a reader who could not see the view's name. Rows are now projected through an explicit
allow-list: a column added to a ranking query is withheld until someone names it on purpose.

**The workspace drill-in leaked its contributor roster.** `workspace_detail` returned its
document unfiltered, guarded only by `can_see` — *may Analytics report on this workspace* —
which is an access decision, not a decision about what a document may contain. It shipped
`topContributors` with names and email addresses at every privacy level, including the strict
one whose entire premise is that no individual is ever named, and
`analyticsWorkspaceVisibility` made that reachable for non-members. Fixed with a single exit
through `redact_workspace_detail`, contributors gated on `can_open` plus membership.

**Guards that fail loudly.** A sweep over the serialised redacted document, a second over the
HTTP response body (the repo's return value is not what reaches a browser), a router-walking
sweep that enumerates the mounted routes rather than a list someone must remember to update,
and a fourth that requires the identifiers to be *present* in a privileged document — a guard
that cannot fail proves nothing.

### Upgrading

**Full detail:** `docs/RELEASE_NOTES_2026-09-11_serving-views-at-scale.md` — what was wrong at
each layer, the value table, rollout order, what to look at to verify it, and the knob that
turns each piece off.

**Clear stale view-cache TTL overrides.** A ConfigMap value beats a new default silently.
`GRAPH_CACHE_CHILDREN_TTL_S`, `GRAPH_CACHE_AGGREGATED_TTL_S`, `GRAPH_CACHE_TOP_LEVEL_TTL_S`,
`GRAPH_CACHE_LAYER_ASSIGNMENT_TTL_S`, `GRAPH_CACHE_CANVAS_BOOTSTRAP_TTL_S` and
`GRAPH_CACHE_CANVAS_EXPAND_TTL_S` pinned at 900 keep the old behaviour with no log line
saying so. Same for `FALKORDB_REPLICA_READ_SETTLE_S` pinned at 30.

**An answer can now live up to `GRAPH_CACHE_LKG_TTL_S` (24 h) when nothing bumps the
generation.** For a graph this platform owns that is exact — every write bumps it. For a graph
written to from outside, the generation moves when the change is *noticed*: a
`source-changed` signal from the loader, or the next drift check. Because the drift check now
honours the schedule, on a daily source that window is up to a day, where a 15-minute TTL used
to re-read within fifteen minutes regardless. Loaders that write FalkorDB directly should call
`POST /aggregation/data-sources/{id}/source-changed` — that is what it is for. Where they
cannot, lower `GRAPH_CACHE_LKG_TTL_S` rather than setting `GRAPH_CACHE_PROMOTE_UNCHANGED=0`,
which also gives up the promotion on graphs we do own.

- Migrations `20260909_1000_observed_tuning` (`data_source_state.observed_tuning`, what the
  last rebuild of a source learned under pressure) and `20260909_1100_job_live_overrides`
  (`aggregation_jobs.live_overrides`, limits raised on a running job); both mirrored in
  `init_aggregation_db`, so a control plane that boots first is fine.
- `AGGREGATION_SCAN_SHRINK_FLOOR` now defaults to 1 (was 10,000): a rebuild narrows all the way
  to one row before it concludes. Set the *Scan floor* knob to restore an early stop.
- The stall window and wall clock accept up to seven days; `timeoutSecs` above 86,400 is no
  longer rejected.

**Run the migration.** `20260908_1000_rollup_storage` adds the nullable
`aggregation.data_source_state.rollup_storage` column (inspector-guarded; the Control Plane's
start-up init adds it too, so a Control Plane that boots before the migration is fine).

**Set `maxmemory` where you want capacity measured.** The capacity card, the drawer block and
the fit check read the same `INFO memory` pair the write budget does; a node without a
`maxmemory` shows as *cannot be measured* with the static cap that governs it.

**Presets no longer pin `maxMaterializedEdges`, and a stored one now overrides the shard.**
An explicit ceiling on a job wins over the measured budget — that is what it is for — so a
25M value left in Ingestion → Freshness → Defaults from an earlier preset will keep every
rebuild at 25M however much memory the shards have. Clear that field (empty = the shard
governs) unless you mean it; the refusal names the ceiling when one governed. Jobs re-triggered
from Job History seed from Defaults, so they pick the change up at once.

**Set `maxmemory` where you want the budget measured.** Every top-level deployment already
passes it; the `deploy/topologies/docker-compose.falkordb-*.yml` files do not, and run on the
static edge cap until they do.

**Run the migration.** `20260907_1000_bytes_per_edge` adds the nullable
`aggregation.data_source_state.observed_bytes_per_edge` column (inspector-guarded; the
Control Plane's start-up init adds it too, so a Control Plane that boots before the migration
is fine).

**Run the migration.** `20260821_1200_event_subject` adds `product_events.subject_id` and its
index, then backfills in Python — SQLite and Postgres spell JSON extraction differently. It is
inspector-guarded, because `0001_baseline` `create_all()`s the current ORM and a bare
`add_column` would make a brand-new environment unbuildable while every migrated database kept
working.

**Nothing turns on by itself.** Analytics is visible to `super_admin`, `org_admin` and
`org_auditor` on deploy and to nobody else.

**Two settings widen disclosure — decide them deliberately.** `analyticsWorkspaceVisibility`
lets Analytics *report on* workspaces RBAC hides from a reader (reporting only; it grants no
access and renders no link they cannot follow). `analyticsShowEmailAddresses` adds addresses
beside colleagues attached to something the reader can already open, never on the
platform-wide activity ranking, and cannot read past `analyticsPrivacyMode`. Both default off
and both changes are recorded in `feature_flag_changes`. `analyticsPublicEnabled` fails closed:
an unreadable flag means privileged-only, because failing open would publish headcount and
workspace existence over a database hiccup.

**Run the scheduler role somewhere** if you want warmed documents and event retention. Neither
is required for correctness, but without it readers pay the aggregation on the read path and
`product_events` grows with no horizon.

**Graph availability: check what you already set.** No migration and no new required
variable — but almost every value the graph-availability fix changed is an environment
knob, and an explicit override beats the new default silently. A deployment that pinned
`FALKORDB_NODES_QUERY_TIMEOUT=5`, or copied the old `.env.example` line
`HTTP_TIMEOUT_GRAPH_SECS=15`, runs the new image and keeps producing the outage the
release removes. The FalkorDB thread count and the client-side deadlines are baked into
the pod args and the frontend bundle, so they need a restart and a rebuild respectively.
`docs/UPGRADE_2026-09-10_graph-availability.md` is the checklist: what arrives on its own,
which overrides to delete, what needs an image, a manifest, or the one restart with
downtime, and how to confirm on `/api/v1/health/deps` that it landed.

### Known limitations

- A single row larger than the graph store's per-query memory ceiling is still terminal for that
  rebuild — the message names which, and the ceiling is now adjustable from Infrastructure. A
  runtime change to the store's limits lasts until the store restarts (the dialog hands over the
  `FALKORDB_ARGS` fragment); the container-memory guard trusts the figure entered or
  `FALKORDB_CONTAINER_MEMORY_BYTES`, since the application cannot read the container limit;
  `THREAD_COUNT`, `OMP_THREAD_COUNT` and `CACHE_SIZE` remain load-time only.
- The scan floor, the chunk sizes and rollup storage change on the next Resume or Re-trigger,
  not on a running job; the time limits, pacing, read concurrency and the scan width are live.
- The read-side ladder covers the aggregated-edges family; trace drills, children and
  top-level pages keep their current behaviour under the store's per-query limits.
- The memory-aware flush reads the worker's cgroup limit; on a host without one only the
  pair cap (`AGGREGATION_MAX_PENDING_PAIRS`) bounds worker memory, as before.
- The status probe and the topology reading can name the same node differently under an address
  remap (the probe reads the env topology, the reading dials each node from the provider's own
  settings); the Infrastructure page unions the two by endpoint rather than joining them, and
  Admin → Graph store shows the announced address beside the dialled one when they differ.
- Replication backpressure protects the replicas of the shard a run writes to. A replica that is
  detached (the master reports none attached) is not waited for — it is flagged on the Graph
  store page instead.
- A node restart is detected from its run id and uptime when it answers again. Why it restarted
  comes from the orchestrator, which the application cannot read; the guide gives the command.
- Per-graph sizes are sampled and refreshed with the topology reading, not live, and are capped
  per node so one snapshot cannot become a load generator.
- Replica reads are eventually consistent within the lag threshold and the settle window. A
  provider whose readers cannot accept that can be pinned to master-only reads. The window
  covers this process's own writes; a write from ANOTHER pod is only bounded by the lag
  threshold.
- The read router reaches past the public API of both redis-py and the FalkorDB client (a
  shard's replicas come from the client's slot map, the READONLY handshake from the load-
  balancing strategy, and a pinned read from rebinding the graph object's own
  `execute_command`). Both are ceilinged below their next major for that reason, and the
  provider's topology line reports the replica share, which is what would show a silent
  regression.
- The topology reading enumerates every data source of every provider each time it is built,
  capped only in what it renders. On a very large catalogue that is work thrown away; capping
  the query instead would make a source past the cap indistinguishable from one whose graph is
  missing, so it is left uncapped until it can be paged.
- A snapshot that fails part way replaces the previous one as a whole or not at all: there is
  no per-node carry-forward, so a node that misses one sweep loses its last good figures until
  the next one reaches it.
- The failing-over memo that makes a restarting node fail fast is per provider, not per shard.
  For the two seconds it holds, a read of this provider's other graph — on a healthy node — is
  told the endpoint that is failing over rather than its own.
- The Full-detail pre-flight is *unknown* until a source has one successful rebuild: the cube
  estimate it needs is recorded on success only.
- A custom role granted **only** `system:analytics:read` gets no nav item: the catalogue spec
  is `["system:admin", "system:org-admin", "system:audit:read"]`, so the client hides what the
  server would serve. The three seeded roles each also hold one of those, so this does not bite
  them.
- Custom ranges are never warmed and pay the read-through cost on first request. Warming an
  unbounded key space is how a warmer becomes a load generator.
- Usage history starts from this release — opens are counted from `product_events`, and
  `view_visits` is an upsert keyed `(view, user)` that only ever held each user's *last* visit.
- Workspace distribution bands cover the workspaces this reader is shown, which for most people
  is a subset; the header says how much of the estate is in view rather than calling two of ten
  "the estate".

---

## [Unreleased] — View sharing that means what it says

### Changed

**Rollups are stored in full detail by default.** Every ancestor-pair
combination is now pre-created — leaf-involving and mixed-level included — so
no canvas granularity can come back thin. This closes a real gap on
self-nesting ontology types (`Node ⊃ Node ⊃ Node`), where the boundary mode's
on-demand reader still reasons in ontology type levels and could return
incomplete mixed-granularity drill answers. The previous default, `auto`,
stored the full cube only while it fit the cube ceiling and fell back to the
depth-diagonal above it.

It applies everywhere without new plumbing, because every automatic rebuild
already resolves its configuration server-side: reconciliation drift and first
builds, the cron drift sweep, the stale-marker reconciler, Refresh rollups, the
projector heal hook, and the Ingestion re-trigger dialog.

**Rollup storage is now a fleet-wide setting an operator owns.** Ingestion →
Freshness → Automation → ③ Act → Advanced switches the whole fleet between
Auto and Always full detail, and every subsequent run picks it up. The
workspace Defaults dialog gained the same control in place of its
"Materialize fine pairs" checkbox.

**Machine-queued rebuilds get the same stall window as a hand-started one.**
`AGGREGATION_STALL_TIMEOUT_SECS` moves 900 → 10800 (3h), matching what every UI
trigger path already sent explicitly. Only the machine paths leave a job's
`timeout_secs` NULL, so they were the only rebuilds being killed for making no
progress for fifteen minutes — on exactly the graphs large enough to do that,
with nobody watching. A progressing job was never affected; this is a
no-forward-progress window, not a runtime cap.

### Fixed

**"Auto" could not turn full detail back off.** Rollup storage had three
meanings but only two wire values: "Auto" was expressed by omitting the field,
and an omitted field means *inherit*. So once a global default of full detail
was stored, the trigger dialog showed "Auto (recommended)" while the job it
queued ran the full cube. `materializeFinePairs` now accepts `"auto"` as a
value, and the dialog resolves an absent field against the default the server
reports rather than assuming Auto.

**Saving one aggregation default no longer erases the others.**
`aggregation_settings.tuning_json` has two editors now, and it was written by
replacement — so whichever saved last wiped the other's fields. It is merged,
like `cadence_json` already was; clearing a value means sending it explicitly
as `null`.

**Picking a performance profile no longer discards the rollup-storage
choice**, and a profile again reads as active once one is set.

### Upgrading

**Rollup storage changes behaviour on upgrade.** A graph whose full cube
exceeds `AGGREGATION_MAX_MATERIALIZED_EDGES` (default 25M, ~12.5GB at ~0.5KB
per edge, sized against ONE shard) now fails its rebuild terminally on
`MaterializationBudgetExceeded` where `auto` would have degraded to the
depth-diagonal and served finer granularities on demand. A forced cube skips
the up-front estimate, so that failure lands part-way through and leaves a
partial cube until the next successful rebuild reconciles it; reconciliation's
breaker suspends a source after three such passes.

Check your largest graph against the budget before upgrading. To keep the old
behaviour fleet-wide, set Rollup storage to **Auto** in Ingestion → Freshness →
Automation (③ Act → Advanced), or set
`AGGREGATION_MATERIALIZE_FINE_PAIRS=auto`. Note that a value stored from the UI
beats the environment variable.

Deployments pinning `AGGREGATION_STALL_TIMEOUT_SECS` should raise it to 10800
to pick up the watchdog change (`deploy/k8s/base/configmaps/worker-config.yaml`
is updated); keep it below `2 × AGGREGATION_JOB_TIMEOUT_SECS` so the control
plane's stale-job backstop stays the backstop.

### Security

**Private views were not private.** The view-access evaluator checked
workspace membership before the visibility tier, so every workspace member —
and every org-level reader — could open any private view in their workspaces.
Worse, `GET /views/facets` had no authentication at all and served every
private view's tags and creator identity to the open internet-facing API, the
popular list leaked workspace-tier views across workspaces, and the stats
endpoint counted views the caller could not read. Visibility now gates first
(private = creator + explicit grantees + workspace admins), every list and
aggregate read filters inside SQL, and the unauthenticated endpoints require
sign-in.

**Sharing state had side doors.** The generic view-update endpoint accepted a
`visibility` field under mere edit rights, and creating a view straight as
`enterprise` skipped visibility authorization entirely. Both are closed: the
dedicated visibility endpoint is the only path, and it now demands the new
`workspace:view:publish` permission for any transition to or from
`enterprise`. Favouriting no longer works on views you cannot read, and two
graph mutations that had shipped under the read gate
(`vocab-alignment/confirm` and the atomic draft-commit path) require
`workspace:datasource:manage` like every sibling write. A request naming a
`dataSourceId` outside the path workspace now 404s — the binding was never
verified before.

### Added

**Enterprise visibility now actually opens.** Any signed-in user can open a
published view from its `/views/{id}` link and the canvas loads, read-only —
expand, trace, and search included. The data plane accepts a view-capability
context (`?viewId=`) pinned to the view's resolved data source; mutations stay
membership-gated. The single-view read returns a per-caller `access` envelope
(capabilities + `dataAccess`) plus the resolved data source and provider so
the canvas can boot without workspace membership.

**Sharing with people and groups is complete.** A signed-in-user directory
(`GET /directory`) replaces the admin-only picker source, grant roles can be
edited in place (`PUT /views/{id}/grants/{grant_id}`), and the Explorer's
"Shared with me" is a real server-side category (explicit grants, not a
visibility approximation).

**Publishing is a journey, not a wall.** A member who can't publish can ask:
the Enterprise option opens a request (with an optional note) that a
publish-permission holder approves or declines with a reason, both recorded on
the view's timeline. Workspaces that prefer no ceremony set their publication
policy to *open*, where anyone who may change a view's visibility may publish
it directly.

### Fixed

**Views stopped claiming their sources were deleted.** View health was
computed in the browser against the workspace list, which only contains
workspaces you belong to — so every view you could see but weren't a member of
(anything shared, published, or seen as an admin) was branded "Source deleted".
Health is a server fact now, from the same predicate the "needs attention"
filter uses, so the badge and the filter can't disagree.

**Layer assignment stopped being denied to people allowed to read.**
`assignments/compute` is a cached read, but it required *manage* — which
silently 403'd every read-only workspace member's canvas, and every visitor to
a shared view. It is gated as the read it is.

**Access-denied messages say something useful.** Inside a view shared with
you, the card now explains that you're exploring read-only and offers to
request edit access, instead of reciting `Missing permission:
workspace:datasource:read`.

### Security

**Break-glass admin access is visible to the owner.** A platform admin opening
someone else's private view records an `admin_viewed` entry on that view's
timeline (deduped hourly). The reach is unchanged and deliberate; it is no
longer silent.

### Upgrading

Pre-upgrade sessions may carry a collapsed `workspace:view:*` wildcard that
satisfies publish checks until they refresh (bounded by the access-token TTL);
force re-login via session revocation if that window matters. Clients that
sent `visibility` through the generic view PUT now receive 422 — use the
dedicated visibility endpoint.

## [Unreleased] — Invite links that actually work, and can be taken back

### Security

**Signing someone out did not sign them out.** Revoking a user's sessions —
whether an admin killing a compromised account or a role change forcing new
claims — wrote the session id to a Redis tombstone list that `/auth/refresh`
never consulted. Worse, a refresh does not reuse the session id; it mints a
fresh random one. So the sequence was: access token rejected once, the browser
silently refreshes (which it does automatically), a brand-new session id comes
back that was never on the list, and the session continues. The only thing that
ever really ended a session was suspending the account, which `refresh` happens
to re-check for other reasons.

Revocation now also stamps `users.sessions_valid_from`, and a refresh token
minted before that instant is refused and its family killed. The Redis
tombstone still covers the minutes until the access token would have expired;
the cutoff covers everything after. Tokens issued before this release carry no
mint claim and are honoured, so upgrading does not sign the estate out.

### Added

**You can manage your own account.** Every account action in this product was
something an administrator did to somebody else — Admin → Users could rename
you, reset your password, suspend you — and there was no screen where you could
do any of it yourself. For the sole System Administrator that meant editing your
own row through a table built for managing other people, and changing your own
password through a form that never asked what the old one was.

**Account settings**, in the profile menu, now covers:

- **Your name**, including an optional **display name** for people whose name
  is not simply their first and last. Clearing it goes back to the derived one.
- **Your password**, which asks for the current one — the only password entry
  point in the product that does, because it is the only one not already behind
  an admin or a one-time token. Changing it signs out every session, including
  the one you are using, which is now true rather than merely claimed.
- **Sign out everywhere**, for when you think somebody else has your session.
- **Recent activity** — password changes, resets and revocations on your
  account, and whether an administrator did them. Nothing previously showed
  these events to the person they were about.
- **Your avatar**, which is now stored on the account. It was a browser-local
  preference, so it silently reset on a new machine and nobody else ever saw it.

**Single sign-on is now genuinely the source of truth for the profile.** It
previously seeded a name at just-in-time provisioning and never looked at it
again — so a rename in the directory never reached the product, and the profile
drifted from the directory permanently. Groups and mapped attributes have always
re-synced on every sign-in; names simply never did.

They do now, and the fields the provider asserts are shown locked and attributed
on the account page rather than as editable boxes whose values quietly revert.
Writes to them are refused for administrators too: being an admin does not make
the edit survive the next sign-in, and an override that silently disappears is
worse than a clear refusal.

Three details make it usable rather than obstructive. It is **per field** — a
directory that releases `given_name` and no `family_name` owns only the first,
because locking whatever an account happens to have linked would hand people a
blank name they could never fill in. It follows **what the provider actually
sent**, so a claim removed from the mapping hands the field back at the next
sign-in instead of staying locked on the strength of an old login. And
**display name is never owned**, which is what keeps the page worth opening for
an SSO account. Where two providers are linked, the one you most recently signed
in with wins — the rule group memberships already followed.

**The account page was rebuilt around identity rather than around a form.** It
opens with who you are — avatar, name, role, and the methods that can sign you
in — instead of a stack of equally-weighted input cards. The password form is
collapsed until asked for (expanded, it was the largest thing on the page),
Save appears only once something has changed and follows you down the page,
and signing out everywhere moved into its own zone rather than sitting beside
an ordinary Save button.

**The default administrator password cannot be kept.** A fresh deployment seeds
an admin from `ADMIN_PASSWORD`, and a log line asking the operator to change it
was the only control — while the value itself is printed in the README, the
quickstart compose file, and every setup doc. When the seeded password is one of
those published defaults the account must now choose a new one at first
sign-in, enforced by the API rather than by a redirect the client could decline
to follow. Supplying your own password skips the prompt entirely. Admin → Users
badges any account still in that state.

**A locked-out sole administrator can get back in.** `Forgot password` sends
nothing — this deployment has no email infrastructure — it flags the request for
an administrator, which for the only administrator is themselves. There is now
`python -m backend.scripts.reset_admin_password --email …`, which prompts for
the password rather than taking it as an argument and revokes every existing
session. Host access is the authorisation model, which is why it is not an
endpoint.

**Reset password is a labelled button.** It was an unlabelled key icon in a row
of unlabelled icons — the single action people come to that screen for, findable
only by hovering things.

### Known limitations

**Account activity starts at upgrade.** The events behind it were always
written, but without the subject columns needed to find them by account without
scanning the table. Only events recorded after this release appear, so an empty
list means "nothing since you upgraded", not "nothing ever happened". The page
says so.

**"Sign out everywhere" includes the device you are on.** Keeping the current
session alive would mean re-issuing its cookies past the revocation cutoff,
which needs session-minting surface on the auth service that is deliberately
being kept thin ahead of extracting it. The button says what it does.

**Email is still not self-editable.** It is the identity-provider key, so
changing it is a re-link, not a text field.

### Fixed

**The admin profile edit returned stale data.** Saving a name change wrote it
correctly but answered with the values from before the edit, because the write
went around SQLAlchemy's identity map while the response read through it. The
database was always right; the screen just did not show it until a reload.
**Signing into one environment logged you out of another, and no session survived a
redeploy.** Users bounced straight back to `/login` after signing in, got logged out on
clicking any section, and saw `Refresh rejected: Signature verification failed` in the
backend log. Moving between two deployments — `dataviz-dev.local` and `dataviz-uat.local`,
even on separate clusters — logged them out of whichever one they left.

Three causes, all in the app layer:

* **Environments were indistinguishable.** Every deployment wrote the same cookie names
  (`nx_access`, `nx_refresh`) and stamped tokens with the same issuer, so a token from one
  was structurally identical to a token from another — only the signature differed. Since
  cookie jars are keyed by *domain*, not by cluster, signing into one deployment simply
  overwrote the other's cookies, and the receiving side could only report an opaque
  signature failure. `AUTH_ENVIRONMENT_ID` now scopes the session cookie names
  (`nx_access_uat`) and binds the environment into the JWT issuer, so the jars are disjoint
  and a cross-environment token fails as a recognisable issuer mismatch. `nx_csrf` is
  deliberately left unscoped — it is read from JavaScript by name, and the double-submit
  check only ever compares it against the header on the same request.
* **Verification accepted exactly one key.** Any change to `JWT_SECRET_KEY` invalidated
  every live session the instant it landed, and because updating a Secret does not restart
  pods, replicas on the old and new key served traffic side by side — with no session
  affinity, the same user flipped between authenticated and 401 request-to-request. That is
  the "click any section and get logged out" symptom. `JWT_SECRET_KEY_PREVIOUS` now holds
  retired keys for verification only, and tokens carry a `kid` header so the right key is
  selected directly.
* **A rejected token was never evicted.** `get_current_user` answered 401 and left the bad
  cookie in place, so the browser re-presented it on every request — and `clear_session_cookies`
  only ever deleted using the *current* process's cookie domain, which cannot match a cookie
  written under a different `AUTH_COOKIE_DOMAIN` or by a sibling environment sharing a parent
  domain. That combination is what made the login loop permanent. Cookies that can never
  verify here are now cleared across every plausible scope (configured domain, host-only, and
  the parent domain), including the pre-scoping names, and the 401 carries a `session_foreign`
  marker so the frontend stops retrying and starts one clean login instead of looping.

Ordinary expiry is explicitly *not* treated this way, so the silent five-minute refresh is
unchanged.

### Added

**`GET /api/v1/auth/diagnostics`** — unauthenticated and secret-free, because it is most
needed exactly when nobody can authenticate. Reports the environment id, issuer, expected
cookie names, active and accepted key fingerprints, whether the request actually arrived over
TLS (honouring `X-Forwarded-Proto`), and for each session cookie presented whether it is
valid, expired, or foreign. The backend also logs an auth fingerprint at startup, so two
deployments can be compared from one `kubectl logs`.

It warns at startup when `AUTH_COOKIE_SECURE=true`, which is worth checking on any `.local`
host: browsers silently discard `Secure` cookies sent over plain HTTP, so login returns 200,
nothing is stored, and the next request is anonymous — indistinguishable from this bug.

### Upgrading

Both new settings are optional and default to today's behaviour.

* Set `AUTH_ENVIRONMENT_ID` per environment (`dev`, `uat`, …) if users can have two
  environments open in one browser. The k8s overlays and the Helm chart now carry it. It must
  be unique and stable — changing it logs that environment's users out once, by design.
* To rotate `JWT_SECRET_KEY` without logging everyone out: copy the current value into
  `JWT_SECRET_KEY_PREVIOUS`, set the new key, deploy, then drop the old entry after
  `JWT_REFRESH_EXPIRY_DAYS`.

### Known limitations

Every k8s overlay still deploys into the same namespace with the same object names and the
same static IP (`deploy/k8s/overlays/*/kustomization.yaml` set no `namespace`/`namePrefix`),
so deploying one environment overwrites another's `app-secrets`, `viz-service`, and ingress.
`deploy.sh setup` also re-mints `JWT_SECRET_KEY` into a per-operator `.env.deploy`, and
applying a Secret does not restart pods. The key ring makes those survivable rather than
session-ending, but they remain worth fixing separately.

### Fixed

**Shareable signup links were unusable.** Anyone who clicked one landed on the login page
instead of the signup form, and the invite was discarded on the way. The `/signup` route was
gated on the `signupEnabled` flag, which knows nothing about invitations — so in the default
invite-only posture (`signupEnabled` off, which is what the flag's own admin copy recommends)
*every* link was dead, for everyone, deterministically. The gate also fired before the flag had
loaded, so it bounced first-time visitors even where self-registration was on. The decision now
lives in the signup page, which can see both the invite and whether the flag has actually
arrived: an invite is never turned away, and nothing is decided on a seeded guess.

**Invited accounts claimed to be self-registrations.** `signup_source` was documented to carry
`'invite'` and never did, which made the column useless for the one question it exists to
answer.

**A team sharing one link hit the rate limiter.** Signup was capped at 5/minute per IP, so the
sixth person behind an office NAT was refused — indistinguishable from a broken link.

### Added

**Invite links are now revocable, countable, and auditable.** They used to be fire-and-forget
tokens with no server-side record: a link pasted into the wrong channel worked for every reader
for up to 90 days, and nobody could tell it had happened. Every link now has a row behind it, so
you can:

- **Revoke** one instantly from **Admin → Users → Manage links**, whatever its expiry.
- **Cap** it to a number of people — the link closes itself once the seats are gone. Enforced
  atomically, so two people clicking a one-seat link at the same moment cannot both get in.
- **See who used it**, and when.
- **Restrict it to an email domain** (`company.com`) — the middle ground between a link anyone
  can use and one pinned to a single address, which is what makes a link safe to post in a team
  channel.

**Invited users are signed straight in.** They were already approved and activated by the
invite; sending them to a login form to retype the password they had just chosen bought nothing.

**Workspace admins can invite into their own workspaces.** Previously only platform admins
could invite anyone at all. The rule that keeps it safe is that you cannot grant what you do not
hold: non-privileged roles only, no organisation-wide groups, and only into workspaces you
administer. Each person sees and revokes only the links they created.

**`inviteLinksEnabled`** — a switch for the invite-link capability, separate from
`signupEnabled` so the two doors can be opened independently. Turning it off is a kill switch:
links already in circulation stop working immediately, not just new ones. The confirmation
dialog tells you how many live links that will kill before you flip it.

**Links say why they failed.** "Invalid or expired" covered four situations with four different
remedies. A recipient is now told whether the link was revoked, ran out of seats, expired, or
whether invite links are switched off entirely.

**Accept an invite with single sign-on.** An invite meant one thing: choose a password. In an
SSO-only deployment that asked the invitee to invent one that login would then refuse. The
invite page now offers **Continue with &lt;your IdP&gt;**, and the invitation is applied once the
handshake has proved who they are. An invite is only applied to an account with no access yet —
somebody already set up has already been onboarded, and a forwarded link must not add grants to
an established account.

**Invite several people at once.** One list of addresses, one set of settings, one
email-pinned link per person — pinned rather than shared, so each is separately revocable and
each redemption is attributable. Partial success is reported per row: one address already
having an account does not cost the others their invitations.

**Extend or replace a link without losing its history.** **Extend** buys another 30 days (and
more seats on a capped link) while the URL you already shared keeps working. **New URL** issues
a fresh link and stops every URL already sent, keeping the role, groups, seat count and the
record of who has joined on the same invitation. Previously both meant minting a replacement,
which split one invitation across two rows and stranded its history on the dead one.

**A capped link says so.** "2 spots left · Expires in 3 days" on the signup page, so the person
who clicks one too late is not the only one who ever finds out there was a limit.

**Invited users land somewhere useful.** Redemption opens the Getting Started hub once instead
of dropping a brand-new person onto a cold dashboard.

**The notification bell does something.** Its first real content is invite activity: who signed
up through your links, and when. Sending an invitation and never hearing whether it worked left
you with no idea whether to follow up or let it expire.

**Admins can add people directly, one at a time or from a list.** Until now the only way
in was a link somebody had to click — which does not help when there is nobody to hand a link
TO yet: someone starting Monday, an account migrated from another tool, a shared operations
login. **Add people** in Admin → Users creates the accounts outright, with the same role,
workspace and group choices an invite carries, because the account that comes out is the same
account either way.

Three ways the new account can first sign in. The default, **a setup link**, leaves no
password on the account at all — the person chooses their own, so nobody, including the admin
who created it, ever knows it. You can also **set a password yourself** (quick, but you will
know it, and nothing sends it for you), or leave it **SSO-only**. A shared password across a
batch is refused outright: a password twenty people know is not a credential.

A pasted list accepts `Name <a@b.com>` as well as bare addresses, drops repeats, and fills in
missing names from the address — `grace.hopper@` becomes Grace Hopper — with the derived names
shown on the review step rather than discovered afterwards in the user list. Every row reports
its own outcome, so one address that already has an account does not cost the others theirs.

**Creating a link is a wizard, not a wall.** "Invite by Link" asked seven questions at once
— role, workspace, groups, recipient, expiry, seat cap, domain — with no starting point, and
parked the sentence describing the whole invite below the fold, under the fields it was meant
to check. It is now a four-step wizard built to the same pattern as the view and asset
onboarding wizards: its own overlay, a header stating which step you are on, a progress rail
whose completed steps carry a one-line summary of what you chose and can be clicked to go
back, directional transitions, keyboard navigation with a focus trap, and a guard against
closing with work in progress. The steps are *who it's for → what they get → safety →
review*, in that order because the first question is the only one that constrains the others
— and the one the inviter can already answer before opening the dialog, so it carries the
defaults for everything downstream.

**The link itself gets a proper hand-off.** Generating one used to drop a result card into
the same modal shell. It now ends on a success screen: the URL as the hero, monospaced and
copyable in one press, with what the link grants, who it is for, its seats and its lifetime as
tiles beneath — and a plain statement that this is the only time the URL is shown, because the
links list deliberately never returns it again.

**A link's reach is visible before it is minted.** The safety step shows how far the invite
actually reaches — audience, seat cap, lifetime and role, as a single meter with the reasons
written beside it — so "anyone · unlimited · 90 days · org admin" feels different from "one
person · 1 seat · 7 days" at the point of creation rather than in an audit later.

**An open link arrives bounded.** Picking "anyone with the link" used to be the *default*
state, at unlimited uses for 30 days — the widest invite the product can mint, reached by
touching nothing. It now arrives capped at 5 people for 7 days and says so on the way past.
Unlimited is still one click away; the difference is which direction you have to move to get
there. A link pinned to one address defaults to a single seat and no longer offers a seat cap
at all, because it cannot use one.

**Privileged role descriptions are readable.** They were clamped to one line, so every one of
them was cut mid-sentence — "Platform owner. Carries system:admin; implies every permission,
…" — on exactly the choices where knowing what you are granting matters most.

**The email-pin rule explains itself.** Attaching a privileged role or a group to a shareable
link used to grey out the submit button with the explanation in a different column. It now
names the conflict against the audience already chosen and offers both resolutions: pin it to
one person, or take the documented override.

**The links panel leads rather than lists.** It opens on what needs doing — how many links are
live, how many people have joined, and how many are about to expire or run out of seats — and
sorts by urgency so the link you came to deal with is at the top. You can create a link from
the panel that manages them, which previously meant closing it to find a different button.
Search and sort appear only once there are enough links to need them, and a single contextual
tip surfaces things worth knowing (an uncapped link with no restriction on who can use it, for
instance) and disappears when they stop being true.

### Security

Auto sign-in makes the signup endpoint's enumeration-safe response distinguishable for someone
holding a valid invite (the created path sets cookies, the already-exists path does not). This
is an accepted trade, not an oversight: it requires a live invite, every probe is bounded by
that invite's seat cap, and the ledger records who held it. Documented at the call site.

**Node sorting is now enforced by the server.** `nodeSortingEnabled` had no backend half at
all: an admin could switch node sorting off, the canvas would hide the sort menu, and anyone
posting to the view-layout endpoint directly would still set sort modes and custom orders — the
exact "toggle that only hides a button" the feature registry's drift guard exists to prevent.
View-layout writes now strip `nodeSortMode`, `orderKey` and `defaultNodeSortMode` when the flag
is off. It strips rather than refuses, because the canvas rewrites the whole layout on every
gesture and a 403 would block someone for dragging a node; orders already stored are untouched
and still render, exactly as the flag's admin copy promises.

### Fixed

**The feature registry was under-reporting itself.** `nodeSortingEnabled` had no wiring entry
at all and `toursEnabled` declared no UI surfaces despite being read in six components, so the
admin Features page reported both as "not implemented" and two drift-guard tests failed on
`main`. Both now declare what actually exists. The end-to-end registry test has also been taught
the `stage` exemption that `feature_wiring.py` documents and its sibling test already applied —
experimental flags are not required to have a server gate yet, which is the whole reason the
stage exists. Active flags are still checked in full.

**Nothing in the invite dialog had an edge.** Every unselected chip, role row, group row and
text input used the house `border-glass-border` recipe, which in light mode is a *white*
hairline — so inside a dialog that is itself `bg-canvas-elevated`, the form rendered as
floating text and only whichever option happened to be selected looked like a control. Same
root cause as the rows below, fixed the same way, and limited to this flow.

**Invite rows had no edges.** They used the house `border-glass-border` recipe, which in light
mode is a *white* hairline — it works everywhere else because those cards sit on the page
background and take their edge from the fill, but this list lives in a drawer that is the same
colour as the cards, so the rows dissolved into one stream. They now draw a real hairline.
Separately, `bg-accent-lineage/10` and friends emit no CSS at all — Tailwind cannot apply an
opacity modifier to a variable holding a full hex — so every tint in the panel was silently
invisible, including the seat meter's track. This panel now uses the palette colour the token
resolves to, which renders. The same class is used ~850 times elsewhere in the app and is
untouched here; worth a separate look.

---

## [0.2.0] — 2026-07-19 — Versioned Graph: rollback, admin flag, and enable-VC at scale

Version control for a data graph becomes usable on a *real* graph: you can turn it on for a
data source you already have, undo a change you already published, and switch the whole feature
off for a deployment that doesn't want it.

Verified end to end against a live **7.7M-entity** graph (2,083,216 nodes / 5,009,794 edges).

### Added

**Roll back a change you already published.** Two different operations, because they answer two
different questions:

- **Undo this change** — reverses one published revision and *keeps* everything that came after
  it. If later work touched the same items, it can't be undone in isolation; the dialog says so,
  names how many items collide, and offers the way out.
- **Restore the graph to this point** — resets the graph to how it looked at a chosen revision.
  It cannot conflict, by construction, which is exactly why it's the escape hatch when an undo
  can't proceed. Shows the exact impact before you commit to it.

Both add a **new revision**. History is never rewritten, and nothing is destroyed. Available
from the history timeline and from a merged pull request.

**Turn on version control for a data source you already have.** Previously this had to happen
in a single request and was not viable on a large graph. It is now a background job:

- Runs asynchronously — you keep working while it copies.
- **Resumable.** A killed worker picks up exactly where it stopped; it does not start over.
- **Proves itself.** When it finishes you get an integrity report — every item and connection
  counted against the source, every item type and relationship type checked for survival, no
  duplicate identifiers, no dropped connections, and a random sample re-read from the source and
  compared byte-for-byte. On the 7.7M graph: *"scanned 2,083,216 of 2,083,216 items · 5,009,794
  of 5,009,794 connections · 64 of 64 re-checked items match exactly · zero data loss."*
- **Invisible until proven.** Nothing becomes live until the checks pass, so a failed copy leaves
  your data source reading exactly as it did before. There is nothing to undo.
- Live progress with a time-remaining estimate, and — if something goes wrong — a plain-language
  reason plus Resume / Start over / Give up, and a downloadable report.

**An admin switch for the whole feature.** `Admin → Features → Version control`. Turn it off and
the versioning UI disappears and the server refuses versioning writes. Existing versioned graphs
stay **viewable, read-only** — nothing is deleted and nothing is hidden from you permanently.

**Enable-version-control jobs are visible to operators.** `/admin/infrastructure` gains a panel
for copies that are running, stalled, or failed. This matters more than it sounds: a graph being
copied deliberately parks its projection watermark, which made it read as *healthy and in sync*
to every other probe — so a copy that failed days ago, while silently blocking writes to its data
source, showed up as green.

### Changed

**Breaking — API.**

| Endpoint | Before | Now |
|---|---|---|
| `POST /{ws}/graph/bootstrap` | synchronous; returned the result | **`202` + `{jobId, graphId, status}`**; poll `GET /{ws}/graph/bootstrap/status` |
| `POST /{ws}/graph/bootstrap` | no permission check | requires **`workspace:datasource:manage`** |
| `POST /{ws}/graph/resync` | `workspace:datasource:read` | requires **`workspace:datasource:manage`** (see *Security*) |
| canvas write-through | silently enabled version control for you | raises a typed **"enable version control first"** error |

**New endpoints:** `GET /{ws}/graph/bootstrap/status`, `POST /{ws}/graph/bootstrap/retry`,
`POST /{ws}/graph/bootstrap/abandon`, `POST /{ws}/versioning/graphs/{gid}/commits/{cid}/restore`,
`GET  /{ws}/versioning/graphs/{gid}/commits/{cid}/restore-preview`, and the public
`GET /api/v1/features/values` (UI booleans only — no schema, no admin hints, no secrets).

**A data source on a non-FalkorDB provider is now refused up front** with `422
provider_unsupported`, instead of being accepted with a `202` and failing later. The copy is
FalkorDB-shaped end to end; accepting it and failing afterwards left the data source **write-
blocked behind a job that could never succeed**.

**New commit kind `restore` and new job type `bootstrap`** — both require the migrations below.

### Security

**`POST /{ws}/graph/resync` was a write gated on read.** The graph router's blanket dependency is
`workspace:datasource:read`, and that route added nothing on top — so anyone who could merely
*look* at a data source could commit a `sync` to its main branch, overwriting source-authoritative
fields across the whole graph and, with `strategy=external_wins`, deliberately clobbering other
people's edits. It now requires `manage`, like every other write on that router.

Tenant isolation was already sound here (cross-workspace requests already 404'd), so this is a
privilege bug, not a cross-tenant one.

*Also noted, not fixed:* `POST /{ws}/graph/vocab-alignment/confirm` is in the same state — a write
with no permission dependency beyond the router's read.

### Upgrading

**Migrations are mandatory.** Run `alembic upgrade head`. The runtime's `create_all` never ALTERs
an existing table, so an existing database will **not** self-heal:

- `20260713_1200_restore_kind` — allows `commits.kind = 'restore'`.
- `20260713_1400_jobs_bootstrap` — allows `jobs.job_type = 'bootstrap'`. **Widen-only**
  (`required ∪ present`): `graphver.jobs` is a shared, multi-producer table, and a CHECK rebuilt
  from a hard-coded allow-list has wedged Alembic on it before.

**The worker must be running.** Enabling version control is now a job, claimed by the versioning
worker (`python -m backend.app.services.versioning`, or `GRAPHVER_PROJECTION_INPROCESS=1` in dev).
Without it, jobs sit in `pending` forever.

**New tuning knobs** — all optional, all sized for a 10M-entity graph. Full table with defaults and
rationale in [`docs/VERSIONING_E2E.md`](/docs/versioning-e2e#tuning-all-optional-defaults-are-sized-for-a-10m-entity-graph):

`GRAPHVER_BOOTSTRAP_SCAN_WIDTH`, `_SCAN_MIN_WIDTH`, `_EDGE_TARGET`, `_WINDOW`, `_SAMPLE_K`,
`_MERKLE_MAX`, `_RETRY_BUDGET_SECS`, `_RETRY_MAX_DELAY_SECS`, `GRAPHVER_INGEST_POLL_SECS`,
`_STALE_SECS`, `_HEARTBEAT_SECS`, `GRAPHVER_RESYNC_MAX_ENTITIES`.

### Known limitations

**Re-sync holds the whole graph in memory, several times over.** Measured: **2.03 GB of RSS to
compute 808 changes** on a 478,430-entity graph — in one HTTP request, on the web tier. It scales
linearly, so a 7.7M-entity graph would ask for roughly **30 GB** and take the API process down,
along with every request in flight on it.

This is **pre-existing** and untouched by this work. But this release is what makes graphs that
large versionable in the first place, so it now ships behind a guard rather than a crash: re-sync
**refuses** above `GRAPHVER_RESYNC_MAX_ENTITIES` (default 250,000) with `422
graph_too_large_to_sync`, quoting the item count and the memory it would need. Refusing beats an
OOM on every axis — an OOM kills unrelated requests and explains nothing.

The design that removes the guard entirely is written out in
[`docs/versioning/11-resync-at-any-scale.md`](docs/versioning/11-resync-at-any-scale.md).

**Enabling version control is FalkorDB-only.** Other providers are refused with a clear `422`.

**The integrity fingerprint (Merkle root) is deferred above 1,000,000 entities** rather than built
in memory. The integrity checks still run in full, and the report says when it was deferred.

### Verification

The 7.7M-entity run, end to end:

| | |
|---|---|
| copied | 2,083,216 nodes / 5,009,794 edges — **exact match to source** |
| containment (`HAS`) | 2,083,200 → 2,083,200 |
| lineage (`FLOWS_TO`) | 2,926,594 → 2,926,594 |
| duplicate rows | **0**, across a SIGKILL and three resumes |
| sampled items re-read and hash-compared | 64 / 64 identical |
| peak worker memory | **468 MiB** — sized by the window, not the graph |
| projection | fast-forwarded; the source graph was never dropped or reseeded |
