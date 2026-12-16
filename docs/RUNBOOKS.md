# Runbooks

*For platform operators.*

One short procedure for each task that comes up while running {brand}: when to use it, the
commands, what you should see, and how to confirm it worked. Pick the task from the index;
each section links to the page with the full background.

> **Before you start:** the scripts below run inside a backend container, which already has
> the database and service settings. On Docker Compose, run them from your checkout with
> `docker compose exec viz-service python -m backend.scripts.<script>`. On Kubernetes, use
> `kubectl -n <namespace> exec -it deploy/viz-service -- python -m backend.scripts.<script>`
> — the kustomize namespace is `synodic`.

## Pick a runbook

| Task | Use it when |
|---|---|
| [Back up and restore](#back-up-and-restore) | Before every upgrade, on a schedule, and after data loss |
| [Upgrade to a new release](#upgrade-to-a-new-release) | A new release is out |
| [Reset an administrator's password](#reset-an-administrators-password) | The only administrator can't sign in |
| [Rotate the signing key](#rotate-the-signing-key) | `JWT_SECRET_KEY` may be exposed, or is due for rotation |
| [Tell the platform a source changed](#tell-the-platform-a-source-changed) | You loaded data straight into the graph store and want it picked up now |
| [Rebuild lineage rollups](#rebuild-lineage-rollups) | Rolled-up lineage is wrong or stale, or a rebuild failed and the cause is fixed |
| [Check what the placement switch would change](#check-what-the-placement-switch-would-change) | Before you turn on **One placement rule for every view surface** |
| [Recover the graph store](#recover-the-graph-store) | FalkorDB lost data, won't start, or a shard or region is gone |
| [Fix slow or timed-out graphs](#fix-slow-or-timed-out-graphs) | Users report slow canvases, `429`s or timeouts |
| [Subset views and Narrow under load](#subset-views-and-narrow-under-load) | Subset views say "so far" for long, answer `429`, or Narrow is slow |
| [Projection behind or holding changes back](#projection-behind-or-holding-changes-back) | A graph stays "catching up", Data health shows changes held back, or the projection alerts fire |
| [Reads of a graph answer 429 or 503 graph_read_busy](#reads-of-a-graph-answer-429-or-503-graph_read_busy) | A graph's canvas fails to load during or after a large import, or the Postgres-read alerts fire |

## Back up and restore

Postgres holds everything the platform can't rebuild: users, workspaces, views, settings, and
the version history of every source under version control. FalkorDB holds the graphs; Redis
holds job queues, caches and session-revocation records.

### On Docker Compose

1. Stop the stack, so the copy is consistent: `./deploy.sh down`.
2. Back up: `./deploy.sh backup <name>`. It writes `backups/<timestamp>-<name>/` with one
   archive per volume — Postgres, FalkorDB and Redis.
3. Start again: `./deploy.sh up`.
4. Copy the directory off the server, and keep `.env` safe and separate — it holds the
   database password and the credential encryption key.

To restore, check out the release the backup was taken with (or a newer one), run
`./deploy.sh restore backups/<timestamp>-<name>` and type `yes`. It stops the stack, replaces
the three volumes and starts the stack again.

**Verify:** `./deploy.sh status` shows the services healthy; sign in and open a few views.
More, including a nightly schedule:
[Back up and restore](/docs/deployment#back-up-and-restore).

### On Kubernetes

- **Postgres** — use your managed service's backups: for the production overlay, Cloud SQL's
  automated backups and point-in-time recovery. The `dev` and `staging` overlays run Postgres
  in the cluster with no backup job; take a dump when you need one:

  ```bash
  kubectl -n synodic exec postgres-0 -- pg_dump -U synodic -Fc synodic > backup-$(date +%Y%m%d).dump
  ```

  Restore it with `pg_restore` into an empty database before the backend starts.
- **FalkorDB** — the production overlay's CronJob streams a snapshot to a multi-region GCS
  bucket every six hours. Recovery is the [FalkorDB DR runbook](/docs/falkordb-dr).
- **Redis** — holds job queues, caches and session-revocation records rather than data you'd
  restore. Give the coordination instance persistence, as `.env.deploy.example` recommends;
  the cache can be recomputed.
- **Secrets** — keep `.env.deploy` (kustomize) or your Secret's values in your secrets store,
  above all `CREDENTIAL_ENCRYPTION_KEY`: without it, restored provider credentials can't be
  read.

**Verify:** for Cloud SQL, the console lists recent backups; for a dump, the file isn't empty.

## Upgrade to a new release

1. Back up first — [Back up and restore](#back-up-and-restore).
2. If the release has an upgrade note, read it first. For example
   [Upgrading for graph availability (2026-09-10)](/docs/upgrade-2026-09-10) lists the
   overrides to remove for that release.
3. Upgrade:
   - **Docker Compose** — `./deploy.sh update`. It pulls, rebuilds every image and restarts;
     the one-shot `upgrade` service migrates the schema before any backend service starts.
   - **Kubernetes** — follow [Upgrade and roll back](/docs/kubernetes#upgrade-and-roll-back):
     with kustomize you run the schema upgrade yourself before applying the new tag; Helm runs
     it as a pre-upgrade hook.
4. Verify on Docker Compose:

   ```bash
   docker compose ps -a upgrade
   docker compose logs upgrade | tail -n 3
   docker compose run --rm upgrade verify-schema
   ```

   `upgrade` shows `Exited (0)`, its log ends with a line containing `Upgrade complete`, and
   `verify-schema` reports `Schema matches the ORM`.

**If it goes wrong:** the backend services don't start until the schema step succeeds. Read
its log, then [Migrations](/docs/migrations) — `current`, `heads`, `repair` and
`verify-schema` run the same way (`docker compose run --rm upgrade <command>`). To go back,
restore the backup with the previous release checked out.

## Reset an administrator's password

Use this when the only administrator is locked out. The app can't help then: resetting a
password from the app needs an administrator who is signed in, the forgot-password flow sends
people to their administrator rather than issuing a reset link, and restarting doesn't
recreate the first administrator once any account exists. Running the script needs access to
the server or cluster, which is the authorisation.

1. Run the script with the account's email address:

   ```bash
   docker compose exec viz-service python -m backend.scripts.reset_admin_password --email <admin-email>
   ```

   On Kubernetes:
   `kubectl -n <namespace> exec -it deploy/viz-service -- python -m backend.scripts.reset_admin_password --email <admin-email>`.
2. Type the new password at `New password:` and again at `Confirm new password:`. Use at
   least 8 characters. The script never takes the password as an argument, so it stays out of
   shell history.
3. Expect `Password set for <admin-email>. Sessions revoked as of <time>.`

**Verify:** sign in with the new password. The script also cleared any forced password change
and signed out every session the account had.

**If it goes wrong:**

| Message | Fix |
|---|---|
| `No account found for '<email>'.` | Check the address — it's matched in lower case |
| `Account '<email>' is deleted.` | Use another administrator account |
| `Note: the account is '<status>', so the new password will not sign in until it is activated.` | Activate the account first |
| `Aborted: the two entries did not match.` or `Aborted: use at least 8 characters.` | Run it again |

## Rotate the signing key

`JWT_SECRET_KEY` signs every session. Rotate it through `JWT_SECRET_KEY_PREVIOUS`, a list of
retired keys that are still accepted for verification, so nobody is signed out.

1. **Docker Compose only:** add `JWT_SECRET_KEY_PREVIOUS: ${JWT_SECRET_KEY_PREVIOUS:-}` to the
   `viz-service` `environment:` block in `docker-compose.yml` — the shipped file doesn't pass
   it to the container.
2. Copy the current `JWT_SECRET_KEY` into `JWT_SECRET_KEY_PREVIOUS`, and set a new
   `JWT_SECRET_KEY` with `openssl rand -hex 48` — in `.env` (Compose), `.env.deploy`
   (kustomize) or your Secret (Helm).
3. Apply it: `./deploy.sh up`, or deploy and restart the pods
   (`kubectl -n <namespace> rollout restart deployment`).
4. **Verify:** `curl -s https://<host>/api/v1/auth/diagnostics` — `acceptedKids` lists two
   fingerprints and `activeKid` is the new one.
5. After `JWT_REFRESH_EXPIRY_DAYS` (7 days by default), empty `JWT_SECRET_KEY_PREVIOUS` and
   apply again.

Background and diagnostics:
[Running several environments side by side](/docs/multi-environment-sessions).

## Tell the platform a source changed

Use this after loading data straight into FalkorDB — an ETL job, a connector, an import
script — when you want caches cleared and rollups rebuilt now. Usually you don't need it: the
platform notices external changes by itself within about two minutes, and the repository's
own loaders send this signal when they finish. Background:
[Telling us an external data source changed](/docs/feature-external-change-notification).

1. Identify the source by its FalkorDB graph name or its data source id.
2. Send the signal:

   ```bash
   docker compose exec viz-service python -m backend.scripts.signal_data_changed --graph <graph-name>
   ```

   Use `--data-source-id <id>` instead of `--graph` if you have the id. On Kubernetes, run it
   with `kubectl exec`, as shown at the top of this page.
3. Expect the control plane's JSON answer: `gate` says `changed` or `unchanged`, `actions`
   lists what ran, and `jobId` names the rebuild it queued, if any.

| Option | Does |
|---|---|
| `--scope auto` (default) | Acts only if the graph's counts changed: invalidates caches and queues a rebuild |
| `--scope read-caches` | Clears the read caches; no rebuild |
| `--scope rollups` | Queues a rollup rebuild, every time |
| `--scope full` | Both |
| `--reason <text>` | Recorded in the audit trail |
| `--force` | With `auto`, acts even when the counts didn't move (a re-parent or property-only change). Don't add it to routine loads — [here's why](/docs/feature-external-change-notification#do-not-use-force) |

**Verify:** **Ingestion → Freshness** shows the source **Recomputing**, then **Up to date**.

**If it goes wrong:** `error: no live data source found for graph '<graph-name>'` means the
name doesn't match a data source; an HTTP `401` from the control plane means the container's
`AGGREGATION_INTERNAL_TOKEN` doesn't match the control plane's.

## Rebuild lineage rollups

Use this when a source's rolled-up lineage looks wrong or stale, after a failed rebuild once
the cause is fixed, or after recovering the graph store.

1. Open **Ingestion → Freshness**.
2. On the source's row, choose its main action — **Rebuild now**, **Retry rebuild** or
   **Build lineage**, depending on its state — or **Rebuild lineage** from the row's menu.
   - For every source of one provider, use **Refresh provider…** and choose **Rebuild lineage**.
   - For every source at once, administrators can use **Refresh all sources**, choose
     **Full refresh**, and confirm with **Run full refresh**.
3. From the command line instead:
   `signal_data_changed --data-source-id <id> --scope rollups`, as in the previous runbook.

**Verify:** the row shows **Recomputing**, then **Up to date**; the run's detail is in Job
History. Guide: [Data Freshness & Ingestion](/guide/data-freshness).

> **Note:** `backend/scripts/rematerialize_all_graphs.py` is a one-time backfill for graphs
> whose rollups were built before rollup cells carried depth stamps — not a routine rebuild.
> It works only against a standalone graph store and calls the control plane without its
> token, so on a deployment with `AGGREGATION_INTERNAL_TOKEN` use it only to list what needs
> work, then rebuild those sources as above:
> `docker compose exec viz-service sh -c 'DATABASE_URL="$MANAGEMENT_DB_URL" python -m backend.scripts.rematerialize_all_graphs --dry-run'`.

## Check what the placement switch would change

Use this before an administrator turns on **One placement rule for every view surface**
(**Administration → Features → Experimental**), a preview that ships off. For every saved view
with layers, the dry run reports which entities would move to another layer, rules that can
never match, explicit entries that name a layer that no longer exists, and views whose
configuration the server refuses today. It's read-only and doesn't read the switch.

1. Run it:

   ```bash
   docker compose exec viz-service python -m backend.scripts.placement_dry_run
   ```

   Narrow it with `--view <view-id>` (repeatable) or `--workspace <workspace-id>`. Add
   `--json <path>` to also write the full report — inside the container.
2. Read the result: a block for each view that would change, then a last line like
   `3 view(s) would change, of 41 with layers.` The counts come from a sample of each view's
   entities, so read them as estimates.

**Next:** review the listed views with their owners, then turn the switch on —
[Feature Switches](/guide/feature-switches). While it's on, creating a view or saving its
layers refuses a new or changed layer rule that can never match. It's safe to turn off again.

## Recover the graph store

Version-controlled sources rebuild from Postgres; every other source is loaded again from its
source, or restored from a snapshot. The [FalkorDB DR runbook](/docs/falkordb-dr) covers
Kubernetes snapshots, clusters and region loss.

**On Docker Compose,** restore just the graph store from a backup:

1. Put only its archive in a directory of its own:

   ```bash
   mkdir backups/graph-store-only
   cp backups/<timestamp>-<name>/synodic_falkordb_data.tgz backups/graph-store-only/
   ```

2. Run `./deploy.sh restore backups/graph-store-only` and type `yes`. It warns that the
   Postgres and Redis archives are missing, skips them, restores the graph store and starts
   the stack.
3. Bring back what changed after the backup. For each version-controlled source, open a view
   of it and use **Rebuild fast read layer** on the **Data health** tab of its versioning
   panel (shown to people who manage the source). Load directly loaded sources again from
   their source systems.

**Verify:** views open with their graphs, and **Ingestion → Freshness** shows the sources
**Up to date**.

## Fix slow or timed-out graphs

Start from what users report, not from a setting:
[Concurrency and Timeout Tuning](/docs/concurrency-tuning) has a troubleshooting guide by
symptom and the order in which to raise each limit. First, read the API's own report:

```bash
curl -s https://<host>/api/v1/health/deps
```

In it, `resilience.breaker` shows whether slow queries are being counted as outages (the
healthy shape under load is `deadline_timeouts_not_counted` rising while `breaker_opens`
stays flat), and `dependencies.event_loop` says whether one process is wedged. For trends,
use the metrics in [Observability](/docs/observability).

## Subset views and Narrow under load

A subset view's layer is one search, shared by every viewer and every subset asking the same,
and answered from its last complete page while the data changes. Narrow's answers are cached and
shared the same way. A request that waits on another's scan or answer holds no graph admission
and no database connection while it does.

1. **Find which part is short**, from [Observability](/docs/observability):
   - `view_feed_answers_total{outcome="busy"}` or `{outcome="no_slot"}` rising: the feed lanes
     are all scanning. Each API process runs `DEEP_SEARCH_VIEW_FEED_LANE` scans (2) at once.
   - `provider_manager_events{event="graph_shed_process_full"}` rising: processes are at their
     ceiling of graph reads. It is sized from the graph-read pool
     (`DB_GRAPH_READ_POOL_SIZE` + `DB_GRAPH_READ_POOL_MAX_OVERFLOW`).
   - `graph_cache_unreachable_total` rising: the cache's Redis is down or slow. Each process now
     computes for itself; bring Redis back first.
   - `search_raw_labels_total{answer="read"}` rising with every request rather than every data
     change: the label scan isn't being shared, which also points at the cache's Redis.
2. **If the lanes are short and the graph store has room**, raise
   `DEEP_SEARCH_VIEW_FEED_LANE` a step at a time. The fleet runs lane × API processes scans at
   once: size it to what FalkorDB takes, not up with the number of viewers.
3. **If the data changes often**, raise `DEEP_SEARCH_VIEW_FEED_REUSE` (300 s): layers answer
   their last page for longer before they scan again. Readers never see a rescan's rows so far.
4. **If one workspace takes the store's time**, turn on `FAIR_SHARE_ENABLED` and set
   `FAIR_SHARE_VIEW_FEED_RATE` / `_BURST` (feeds) and the trace bucket (Narrow, previews and
   list views' updates use it).
5. **A list view stuck on "Updating"** is let go when its lease lapses (5 minutes); the next
   opening takes it on.

## Projection behind or holding changes back

Published changes reach the fast read layer (FalkorDB) through the projection. While it is
behind, reads keep the version it last finished, complete, and the view's sync chip says an
earlier version is showing ("Showing #12 · writing #14"): nothing is lost, only not the newest yet.
A graph whose key holds no version (written from nothing after a move, or evicted) reads from
Postgres meanwhile, slower and without its lineage summaries.

1. **See which graph, and why**, on its **Data health** tab (Versioning panel → Data health):
   - **Backoff**, with failed attempts and the next try: passes are failing. The last error says
     why. Each failed pass waits longer before the next, up to 15 minutes.
   - **Held back**: changes that couldn't be written even on their own, each with its error.
     Everything else is published; they are retried every 5 minutes
     (`GRAPHVER_PROJECTION_QUARANTINE_RETRY_SECS`) and on every new publish.
2. **If passes fail with "Query timed out"** they should no longer stay failed: each statement
   splits in half until it fits the store's budget. Look at
   `graphver_projection_splits_total`. A rise that levels off is the ladder sizing itself. One that
   keeps climbing, with passes still failing, means even single rows don't fit: the store is
   overloaded. Check its CPU and memory, and that `cluster-node-timeout` isn't set lower than the
   writes need.
3. **If passes fail to connect,** bring the graph store back first ([Recover the graph
   store](#recover-the-graph-store)); passes resume on their own.
4. **If changes stay held back after the store is healthy,** use **Rebuild fast read layer** on
   Data health: a rebuild rewrites every entity from Postgres and clears what was held. To have a
   stuck entity fail its passes instead, as before this release, set
   `GRAPHVER_PROJECTION_QUARANTINE=0`.
   - A graph whose verify finds it short of history, or whose window keeps failing, is rebuilt
     on its own. Its last error says "rebuilding on its own: …" until the rebuild publishes, and
     `graphver_projection_escalations_total` counts it. A large one is rebuilt a page at a
     time, across passes of at most 5 minutes each (`GRAPHVER_PROJECTION_PASS_MAX_SECS`).
5. **If a large import lands slowly** while reads are fine, that is the projector pacing itself:
   after each write it pauses a share of the time the write took, longer while reads on the same
   node are starving (`graphver_projection_yields_total`), and no write runs longer than
   [Longest write](/guide/versioned-graph-settings#updates-writeceilingsecs). To land imports faster at the
   readers' expense, lower [Pause after a write](/guide/versioned-graph-settings#updates-pacingratio) under
   Admin → Versioned graphs → **Settings** → **Updates & loading**; it applies to the next
   statement.
6. **Confirm:** Data health shows the graph caught up, with nothing held back, and
   `graphver_projection_lag_seconds_max` falls back to 0.

## Reads of a graph answer 429 or 503 graph_read_busy

While the graph store holds a version of a graph, its reads stay there, at the version it last
finished, during an import or a rebuild. A graph it holds no version of — never loaded, written
from nothing after a move, evicted — is read from Postgres: its published version a page at a
time through its head pointers, an earlier version or a fork's by composing it from the version
log. Those reads are bounded, so one large graph can't take the database connections
every other read needs: past [Reads at once per graph](/guide/versioned-graph-settings#database-readspergraph)
or [Reads at once per process](/guide/versioned-graph-settings#database-readsperprocess), a read answers `429`;
one that runs past [Longest read](/guide/versioned-graph-settings#database-readtimeoutms) answers
`503 graph_read_busy`. Both carry `Retry-After`, and the app retries them.

1. **See which graph:** the API logs `graph_read_busy` with the graph id, and the graph's
   **Data health** tab shows why the store holds no version of it (evicted, loading, a move).
2. **If it is evicted or waiting for room,** it loads on the next read when there is room
   ([17 §16](/docs/versioning-forks-and-residency#16-turning-residency-on)): give its master more
   memory, or set its class to **Always** so it stays loaded (in its settings: **Settings…** on its
   row in Admin → Versioned graphs).
3. **If it is loading,** wait for the load; its reads return to the graph store when it lands.
   - **Its lists come in id order rather than by name, and a search finds only exact urns
     and qualified names,** while the projection lane is still naming the heads of a graph made
     before `20261215_1000_gv_heads_names` (about 4 minutes per million nodes on 4 CPUs, a few
     minutes a pass). To name every graph now, run
     `python -m backend.app.services.versioning.heads_identity` once.
   - **Its top level's first page comes in id order** while its alphabetical order is being
     found, once a version in each web process, and for 5 minutes after finding it failed. The
     web process logs why it failed (`ordering … failed`).
   - **The search panel's search box finds names that start with the text, and exact names,
     urns and qualified names,** with a note saying so. Other searches (properties,
     descriptions, relationships) say search isn't available until the graph has loaded. Counts
     and the Properties panel's property catalog wait and come back by themselves once it has:
     they answer `503 graph_catching_up`, which the app retries for up to 3 minutes (the
     Properties panel says it's waiting for the graph), and the next ask after that reads again.
   - **A draft past `GRAPHVER_DRAFT_OVERLAY_MAX` changes is read from Postgres too,** a page at a
     time, whatever the graph's size. To have drafts of graphs past a size overlaid instead, as
     before this release (each web process builds the whole draft: about 1.4 GB and 40 s for
     500,000 changes), set `GRAPHVER_DRAFT_PG_MAIN_MAX` to that size.
4. **If many graphs are read from Postgres at once,** check what their readers get while they
   update: Always the latest, the default [Read mode](/guide/versioned-graph-settings#reads-mode), reads a
   graph behind its head from Postgres, and so does any mode once a graph is further behind than
   [Most versions behind](/guide/versioned-graph-settings#reads-maxversionsbehind). The inventory in Admin →
   Versioned graphs filters graphs by the read mode in force.
5. **Only if the database has room to spare,** raise **Reads at once per process** or **Longest
   read** (Admin → Versioned graphs → **Settings** → **Database reads**); they apply to the next
   read. Lowering them protects the rest of the platform at that graph's expense.
6. **Confirm:** `graphver_pg_read_slots_shed_total` and `graphver_pg_read_timeouts_total` stop
   rising.

## Where to next

- [Observability](/docs/observability) — to be warned before users report a problem.
- [Self-Host Deployment](/docs/deployment) — the Compose commands these runbooks use.
- [Deploying on Kubernetes](/docs/kubernetes) — the cluster equivalents.
- [Migrations](/docs/migrations) — when a schema step fails.
