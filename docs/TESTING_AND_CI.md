# Testing & CI

*For New Engineers and anyone opening a pull request.*

What runs when you open a pull request, which of it can stop your merge, and how to run every check on your machine before you push. Use the first table to read a pull request's checks, the middle sections to reproduce one locally, and the last table when something is red.

> **Before you start:** run commands from the repository root unless a step says otherwise. The backend suites need a virtual environment with `backend/requirements.txt` and `backend/requirements-test.txt` installed, and the frontend suites need `npm ci` in `frontend/` — both are step 3 of [running the apps on your machine](/docs/setup#run-the-apps-on-your-machine-instead).

```mermaid
flowchart LR
    A["Push to a pull request"] --> B["Gating jobs"]
    A --> C["Informational jobs"]
    B -->|all green| D["Ready to merge after review"]
    B -->|any red| E["Fix, push, checks run again"]
    C --> F["Read the result; it never blocks"]
```

## What runs on a pull request

Every workflow lives in `.github/workflows/`. **Fails your PR?** says whether a failing job turns your pull request's checks red. Which checks must be green before a merge is set in the repository's branch protection rather than in these files; the workflow files mark the jobs meant to be required.

| Workflow | Runs on | What it runs | Fails your PR? |
|---|---|---|---|
| **backend-tests** (`backend-tests.yml`) | Every pull request; pushes to `main` | **Backend connectivity + provider suite (required)**: the unit tests selected by keyword (FalkorDB, Redis, providers, aggregation, insights and more), then every file named in `backend/tests/ci-required-files.txt`. Python 3.11. | Yes |
| | | **Live FalkorDB pipeline (informational)**: the aggregation rebuild and the search engine against a real FalkorDB v4.22.6 | No — `continue-on-error` |
| | | **Versioned graph against Postgres + FalkorDB (import and export required)**: the `GRAPHVER_E2E` suite against real Postgres, FalkorDB and Redis. The import and export files (`backend/tests/ci-import-export-e2e-files.txt`) run first; then the rest of `backend/tests/ci-versioning-e2e-files.txt` | Yes, for the import and export files; the rest is `continue-on-error` |
| | | **Full backend suite (informational)**: every unit test (`-m "not integration"`) | No — `continue-on-error` |
| **frontend-tests** (`frontend-tests.yml`) | Every pull request; pushes to `main` | **Frontend unit suite (required)**: `npx vitest run`, which includes the documentation checks. Node 20. | Yes |
| **graph-scale** (`graph-scale.yml`) | Every pull request; manual runs; nightly. On a pull request that changes none of what it measures (the new Graph canvas, the canvas store, the hydration hook, the board's harness, its budgets and this workflow), it passes at once and says so, so it can be a required check | **Graph board at scale**: `npm run harness:graph:scale` on the harness's production build. A settled step with overlapping cards, the page throwing, the board holding more than its heap budget (after the 300-step churn, and with 100,000 entities loaded; its stand-in server's caches dropped), or a timing past its CI ceiling (`ci` in `graph-budgets.json`: the larger of the target and the worst of 24 CI runs plus 25%, so it catches a regression on CI's runners) fails it. Timings are recorded, uploaded as `scale-results.json` and printed as met or missed against the scale phase's targets (`graph-budgets.json`; a miss agreed with the maintainer, listed there under `missed`, prints as an agreed miss while it stays within the worst run agreed, as the [release criteria](/docs/graph-board-release) record), never gated: a shared runner's timings are too noisy, so the release bar is a local run on the production build. The nightly run (a schedule, which GitHub runs from the default branch only, or a manual run with `nightly`) runs the churn for 1,000 steps seeded with the day's date, and the board's property tests 500 times (`GX_PROP_RUNS=500`) | Yes |
| **Guards** (`alembic-guards.yml`) | Pull requests to `main`; pushes to `main` | **Revision ids fit alembic_version(32)**: migration revision ids are 32 characters or fewer, the migration chain ends in one head, the lineage record (`backend/alembic/other_lines.json`) reaches this chain, the upgrade Job's recovery is off in every deployment's defaults and on in the dev presets, and every column `init_aggregation_db` adds has a migration. **A merge keeps every database's place in the migration chain**: no revision `main` has is dropped or given new parents, and no revision a branch pushed comes in with other parents; a changed file of a migration `main` has is flagged as a warning (see `docs/MIGRATIONS.md`). **Every feature flag is really wired**: each switch's declared gates exist. **Configuration reference matches the code**: `docs/CONFIGURATION.md` matches the backend's environment-variable reads. Pure file parsing; seconds. | Yes |
| **Schema** (`schema.yml`) | Pull requests to `main`; pushes to `main` | Against a real Postgres 16: **A fresh database installs at head**, **An existing database moves onto this PR** (built at the base branch's head, then upgraded; every step required; then squawk lints the SQL the PR's migrations ran, report-only), **The migration chain still replays from empty**, and **The upgrade Job places, refuses and recovers as it should** (`tests/test_upgrade_foreign_stamps.py`, `tests/test_upgrade_extras.py`). Each runs `verify-schema`; the fresh install also checks that the role and permission rows were seeded. | Yes |
| **security-scan** (`security-scan.yml`) | Every pull request; pushes to `main`; Mondays 06:00 UTC; manual runs | `npm audit --audit-level=high` for `frontend` and `landing`; `pip-audit` on both backend requirement files; a Trivy filesystem scan for fixable HIGH and CRITICAL vulnerabilities; a Trivy configuration scan | Yes, except the configuration scan, which only reports |
| **CodeQL** (`codeql.yml`) | Pull requests to `main`; pushes to `main`; Mondays 06:00 UTC | Static analysis of the Python and JavaScript/TypeScript code with the `security-and-quality` queries | Findings appear as the repository's code-scanning alerts |
| **Dependency review** (`dependency-review.yml`) | Pull requests to `main` | Fails if the pull request adds a dependency with a known vulnerability of moderate severity or higher, and comments a summary when it does | Yes |
| **Dependabot auto-merge** (`dependabot-auto-merge.yml`) | Pull requests opened by Dependabot | Queues a squash merge for patch and minor updates; it completes only once the required checks pass. Major updates wait for a person. | No — automation |
| **build-images** (`build-images.yml`) | Version tags (`v*`), manual runs, and pushes to one deployment branch | Builds six images (`viz-service`, `aggregation-controlplane`, `aggregation-worker`, `stats-service`, `frontend`, `seed`), scans each with Trivy (fails on fixable HIGH or CRITICAL), and pushes them to Docker Hub | Not a pull-request check |

Two more things to know:

- A new push to the same branch cancels the run in progress for **backend-tests**, **frontend-tests** and **Schema**.
- Dependabot opens weekly update pull requests for Python, npm, Docker base images and GitHub Actions, grouping minor and patch updates (`.github/dependabot.yml`).

## Run the checks on your machine

### Backend unit suites

The required job, exactly as CI runs it:

```bash
cd backend
python -m pytest tests/ -q -m "not integration" \
  -k "falkordb or preflight or warmup or circuit or redis or bus or provider or probes or manager or aggregation or insights"
python -m pytest -q -m "not integration" $(grep -vE '^\s*(#|$)' tests/ci-required-files.txt)
```

The full suite, which CI runs as information only:

```bash
cd backend
python -m pytest tests/ -q -m "not integration"
```

While you work, run one file or one test: `python -m pytest tests/test_branding_endpoint.py -q`, adding `-k <part-of-a-test-name>` to narrow it.

Unit tests need nothing running. `backend/tests/conftest.py` gives every test an in-memory SQLite database (`db_session`), an HTTP client for the API signed in as a test administrator (`test_client`), every feature switch at its default, and a test-only signing secret.

`backend/pytest.ini` declares two markers:

| Marker | Meaning |
|---|---|
| `integration` | Needs live services. `-m "not integration"` leaves these out, which is what CI does. |
| `slow` | Declared; no test uses it today. |

Most suites under `backend/tests/integration/` also skip themselves unless you opt in, usually with `GRAPHVER_E2E=1` (versioned graphs and drafts, against Postgres) or `RUN_FALKOR_LIVE=1` (against a real FalkorDB). [Local Integration Testing](/docs/integration-testing) walks through both.

### Guards

The guard tests parse files and import only plain configuration modules, so they need nothing but `pytest`. That is how CI runs them, and why it passes `--noconftest`: the shared `conftest.py` imports the whole backend.

```bash
python -m pytest backend/tests/test_alembic_revision_lengths.py \
  backend/tests/test_alembic_single_head.py backend/tests/test_alembic_lineage.py \
  backend/tests/test_upgrade_presets.py backend/tests/test_helm_backup.py \
  backend/tests/test_additive_migrations_mirror.py \
  backend/tests/test_feature_wiring.py -q --noconftest
python3 backend/scripts/export_config_reference.py --check
```

The merge-chain check reads every branch's history, so fetch it first:

```bash
git fetch --prune origin '+refs/heads/*:refs/remotes/origin/*'
python -m backend.scripts.check_migration_chain <a checkout of main>
```

It exits 1 and names what to fix: a revision to put back, or to give a new id.

The pytest run ends with a `passed` count and no failures. The configuration check prints `docs/CONFIGURATION.md is up to date.` when the page matches the code; otherwise it prints a diff, says `docs/CONFIGURATION.md is out of date`, names the command that regenerates it, and exits 1.

### Schema checks

These need an empty Postgres. A throwaway container on port 5433 keeps your development database out of it:

```bash
docker run -d --name schema-check -p 5433:5432 \
  -e POSTGRES_USER=synodic -e POSTGRES_PASSWORD=synodic -e POSTGRES_DB=synodic \
  postgres:16.14-alpine
docker exec schema-check pg_isready -U synodic     # repeat until it says "accepting connections"
export MANAGEMENT_DB_URL=postgresql+asyncpg://synodic:synodic@localhost:5433/synodic
python -m backend.scripts.upgrade upgrade
python -m backend.scripts.upgrade check
python -m backend.scripts.upgrade verify-schema
docker rm -f schema-check
```

That is the **fresh install** job: each command exits 0 on success, and `upgrade` ends with `Running stamp_revision 0001_baseline -> <latest-revision>`. For the **chain replay** job, start a new empty container and run `python -m backend.scripts.upgrade upgrade --no-fast-path` instead. For the **forward migration** job, migrate the empty database from a checkout of `main` first (for example `git worktree add --detach ../main-check origin/main`, then run `python -m backend.scripts.upgrade upgrade` from `../main-check`), then run `upgrade`, `check` and `verify-schema` again from your branch. For the **upgrade paths** job, keep the container running and, from `backend/`, run `GRAPHVER_E2E=1 python -m pytest tests/test_upgrade_foreign_stamps.py tests/test_upgrade_extras.py -q`: each test makes a database of its own on that server and drops it after. [Database Migrations](/docs/migrations) explains what each job catches.

### Live FalkorDB tests

The informational live job, against the FalkorDB version CI uses:

```bash
docker compose -f docker-compose.test.yml up -d falkordb
cd backend
RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \
  python -m pytest tests/integration/test_aggregation_pipeline_live.py -q
```

CI runs the job's other live files the same way, each step naming its own (`live-engine` in `.github/workflows/backend-tests.yml`). The board's stored helpers have one step:

```bash
RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 python -m pytest \
  tests/integration/test_board_helpers_live.py tests/integration/test_board_helpers_backfill_live.py \
  tests/integration/test_board_stored_counts_live.py tests/integration/test_children_lineage_typed_live.py \
  tests/integration/test_ancestor_chains_stored_live.py tests/integration/test_search_words_live.py -q
```

`test_board_helpers_live.py` is the churn test: 2,000 random windows of writes (`HELPERS_CHURN_WINDOWS` and `HELPERS_CHURN_SEED` change the run), after each of which every stored count must equal a recount. Tests that need a cache Redis use database 1 of the same server unless `BOARD_PLANS_CACHE_URL` names another. `test_helpers_keeper_live.py` also needs Postgres (`GRAPHVER_E2E=1`), so it runs with the versioned-graph files.

> **Tip:** If your development stack is running, its FalkorDB already holds port 6379. Start the test one with `FALKORDB_PORT=6390 docker compose -f docker-compose.test.yml up -d falkordb` and pass `FALKORDB_PORT=6390` to the tests.

The last step loads a key whose board helpers are trusted again, each way FalkorDB builds its indexes again (`GRAPH.COPY`, `DUMP` and `RESTORE`, `DEBUG RELOAD` and a restart), and checks the top level after each. Locally, `DEBUG RELOAD` runs only where the server allows debug commands (add `--enable-debug-command yes` to the service's `REDIS_ARGS`), and the restart only with a command for it; each is skipped otherwise:

```bash
FALKORDB_RESTART_CMD="docker restart synodic-test-falkordb" RUN_FALKOR_LIVE=1 \
  python -m pytest tests/integration/test_board_roots_reload_live.py -q
```

Without Docker, load FalkorDB's v4.22.6 `falkordb-x64.so` release asset into a `redis-server` 8 (the recipe is in `docker-compose.test.yml`). `falkordblite` 0.10.0 bundles FalkorDB 4.18.3, whose indexes lose their zero entries when they are built again: there the board reads its top level walking parents, and the reload test expects the index to come back short rather than whole.

### Frontend unit suite

```bash
cd frontend
npx vitest run                          # the required job
npx vitest run src/components/docs      # one folder
npx vitest run src/components/docs/docsIntegrity.test.ts   # one file
```

The suite runs in jsdom with `src/test/setup.ts` and a 20-second per-test timeout (`frontend/vite.config.ts`). Every test starts in the Technical view, which `setup.ts` sets, so the full toolset is on screen; a test of the Business view sets `usePersonaStore.setState({ mode: 'business' })` in its own `beforeEach`, or inline. The full run takes several minutes, so run the files you touched first. CI uses Node 20; the repository and the frontend image use Node 24 (`frontend/.nvmrc`).

The new Graph canvas's property tests (`src/components/canvas/graph/__tests__/scale/`) draw random estates — deep chains, wide containers, shared folders, loops, an entity that holds itself — and random boards over them, and hold every arrangement to the no-overlap gate, the visible model to its rules, the store's order to changing nothing, and the navigator to listing every row once. Each runs 20 times in the required job; `GX_PROP_RUNS=500 npx vitest run src/components/canvas/graph/__tests__/scale` runs more, as the nightly **graph-scale** run does, and `GX_PROP_SEED=<seed>` replays a failure with the seed fast-check printed.

### The new Graph canvas in a browser

Three scripts drive the new Graph canvas (`graphExplorerEnabled`) in Chromium with real pointer presses. Each fails on overlapping cards, a card outside its frame, or a step that doesn't land, and writes screenshots to `frontend/.harness/` (ignored by git).

| Script | What it drives | Run (in `frontend/`) |
|---|---|---|
| `scripts/graph-shot.mjs` | The harness page over a generated estate of millions of entities, with no back end: the visual fixtures. `edit`, `grip`, `connect`, `review` and `status` edit in a draft the harness opens on its view (`draft=1`), and never save. `rules` paints with display rules, `status` stacks a banner, pills and the dock, `empty` opens a blank model (`empty:failed`: one whose load failed), `filter` narrows a table's columns, `isolate` shows only what a search matches, `shortcuts` checks `?`, Esc and ⌘0, `alias` draws an entity two open containers hold once and a card in its place in the other (Islands and Tree; Flow draws it once), `pause` stops Open level at its checkpoint and goes on (its two landings, 2,000 and then 200 on a board drawing 2,000, print their longest task rather than meet the dev build's budget: `graph-scale` times such landings on the production build), and `map` checks the board's own map. `keyboard` tabs onto a card and checks its focus ring at three zooms, ↓ to the next card, Shift+F10's menu and Esc back to the card. `top`, `deep`, `navigator`, `keyboard` and `trace` also run axe over the page, and fail on a serious or critical finding; `KNOWN_AXE` names the findings in code the board shares and doesn't own (today the trace dock's three buttons named in other words than they show, shared with the Context View) | `npm run harness:graph` for all of them, or `node scripts/graph-shot.mjs deep tree:dark` for some |
| `scripts/graph-scale.mjs` | The harness's production build over a scale estate of about 5.3 million entities; the **graph-scale** workflow runs it. `scale-churn` takes random steps — open, close, Show more, switch the arrangement, close all, go to an entity, focus inside, back out, drag a card in Islands — checking the gate at every settled step and counting, without gating, gliding cards that cross still ones; `--steps=N` sets how many, and `--seed=N` replays a run (each run prints its seed) | `npm run harness:graph:scale`, or `npm run harness:graph:scale -- scale-wide` |
| `scripts/graph-live.mjs` | The real app: the API, FalkorDB with the demo seed and the dev server | `node scripts/graph-live.mjs` |

`graph-live.mjs` sets up what it needs through the API, and does it again only where something is missing: the FalkorDB provider, a workspace over the `nexus_lineage` seed graph, its aggregation, version control on its data source, a Graph view made the way the view wizard makes one, a display rule on it that tints the datasets just inside SILVER, and the preview switch. It adopts the versioned graph onto a key the platform owns, where the projector keeps the stored helpers the board reads, and checks that the top level and every container's children read the same, in order and with their counts, as they did on the seed's own key (one way: a later run finds the graph adopted and compares the helpers' answers with themselves). Then it walks the board: the first screen, three levels opened, Islands, Flow and Tree, a search and its hit, a trace from that hit and back (the board as it was), the Types tab, Focus inside and back, a card dragged and the page reloaded, the view's default saved and cleared, Business and Technical, the rule's tint and chip on SILVER's datasets (and on nothing else), a dataset's columns filtered and cleared, Show only for a search and back to Highlight, ⌘0 and the list of keys (`?`), the keyboard (Tab onto the board's one tab stop, a card with a name and a focus ring; ↓ to the next card, selected; → to open a container and → again to step inside, ← back out and ← again to close it, each said in the board's status region; Shift+F10 for the card's menu and Esc back to the card; T on a row of the structure panel to trace it, and Esc out of the trace), and Open level twice, a level at a time. Last, it edits in a draft: a new draft from **Edit**, a dataset renamed with F2, one added with the builder and moved into another container by its grip, a link drawn from its handle, Review & Save, the page reloaded in the draft (all of it still there, marked saved), and the draft discarded (none of it on Published). Any console error or failed request (5xx) fails the walk; refusals (4xx) are listed for you to read. Before you run it:

- The stack is up, with Vite on `http://localhost:5173` (or pass `--app=<url>`), and the demo graph seeded ([Developer Setup](/docs/setup#load-demo-data)). Run the API with `AUTH_COOKIE_SECURE=false` when you serve the app over plain http, or its cookies don't come back.
- It signs in as `GRAPH_LIVE_EMAIL` (default `admin@nexuslineage.local`) with `GRAPH_LIVE_PASSWORD` (default `ADMIN_PASSWORD`). If the account must change its password first, set `GRAPH_LIVE_NEW_PASSWORD`; the script changes it once and signs in with it from then on.
- The stats service is running if you want the Types tab's counts.
- Once the walk has turned version control on, Postgres holds the graph and FalkorDB is a copy of it. If FalkorDB comes back empty after a restart, don't seed it again (the seed makes new ids, which the version history doesn't know): rebuild it from Postgres as an admin with `POST /api/v1/{ws_id}/versioning/graphs/{graph_id}/projection/rebuild`, and wait until `GET …/graphs/{graph_id}/watermark` reads fresh and idle.

### The board's reads at scale

`backend/scripts/bench_board_scale.py` seeds FalkorDB with the same scale estate the harness draws, then times the board's own requests at each number of readers you pass. It prints each request's p50 / p95 / max beside its target in `backend/scripts/board_budgets.json`. It starts its own FalkorDB (falkordblite) unless you pass `--host`. No workflow runs it. Run it on a quiet machine, from the repository root:

```bash
PYTHONPATH=. python backend/scripts/bench_board_scale.py --helpers --readers 1,4,8 --out board.json
```

- **The estate's size.** `--roots 10` seeds about 730,000 entities in well under a minute. Without `--roots` it seeds the whole estate: 5,326,381 entities and 6,129,904 relationships in about 10 minutes, and `--helpers` writes them in about 18 more. FalkorDB's process then holds about 10 GB, so give it a machine with 16 GB and nothing else running. The three levels of readers take about 45 minutes.
- **`--helpers`** writes the board's stored helpers on the key first, so the reads use them. Leave it out to time the reads that count live.
- **`--keep --data-dir <dir>`** keeps the seeded key. A later run with the same directory loads it instead of seeding, which is a restart: its load time is the report's `server.startS`.
- **`--profile`** saves each statement's `GRAPH.PROFILE`.
- **The engine.** falkordblite 0.10.0 runs FalkorDB 4.18.3, but the platform pins 4.22.6. To time 4.22.6, download `falkordb-x64.so` from FalkorDB's v4.22.6 release and name it in `FALKORDB_MODULE`.

### Documentation checks

Three Vitest files guard the in-app readers. They run in the required frontend job; to run just them:

```bash
cd frontend
npx vitest run src/components/docs/docsIntegrity.test.ts \
  src/components/docs/mermaidDiagrams.test.ts \
  src/features/tour/tourAnchors.test.ts
```

| Test | What it checks |
|---|---|
| `docsIntegrity.test.ts` | Every registered page loads and isn't empty; every `/docs/<slug>` and `/guide/<slug>` link resolves; every `#anchor` matches a heading on the page it points at; a relative `.md` link opens the file it names; guide pages link by route only; every doc has a Diátaxis type; images under `/docs-assets` exist; no raw HTML; no GitHub links; repository-only files stay out of the readers; tour buttons name a tour that can start from the docs |
| `mermaidDiagrams.test.ts` | Every `mermaid` block under `docs/` parses with the installed Mermaid |
| `tourAnchors.test.ts` | Every guided-tour step points at a `data-tour` anchor that exists in the source |

[Contributing](/docs/contributing#add-a-documentation-or-guide-page) shows how to add a page that passes them.

### Lint and type checks

Neither is a CI gate yet: both report errors on `main` today. They still catch real mistakes in the files you changed.

```bash
cd frontend
npx eslint src/path/to/YourFile.tsx     # one file
npm run lint                            # everything, zero warnings allowed
npx tsc --noEmit                        # type-check
```

No Python linter, formatter or type checker is configured.

### Security scans

```bash
(cd frontend && npm audit --audit-level=high)
pip install pip-audit
pip-audit -r backend/requirements.txt
pip-audit -r backend/requirements-test.txt
```

`pip-audit` fails on any known vulnerability; `npm audit` here fails on high or critical ones. If you have Trivy installed, `trivy fs --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 .` matches the filesystem scan.

## CI is red — what now?

Open the failed job's log; the last lines name the failing test or file. Then:

| Red job | What it usually means | What to do |
|---|---|---|
| Backend connectivity + provider suite (required) | A gated backend test fails | Run [the two commands](#backend-unit-suites) locally and fix the test or the code. Don't take a file out of `ci-required-files.txt` to get green. |
| Frontend unit suite (required) | A Vitest test fails | `npx vitest run <file>` in `frontend/` |
| A documentation test | A dead link or anchor, raw HTML, a Mermaid syntax error, or a page without a Diátaxis type | The failure message names the page and the problem; see [Contributing](/docs/contributing#add-a-documentation-or-guide-page) |
| Revision ids fit alembic_version(32) | A revision id longer than 32 characters, a chain with two heads, an entry in `init_aggregation_db`'s additive list that isn't a complete SQL statement, or a column it adds without a matching migration | Shorten the id (and every `down_revision` that names it), add a merge revision (`alembic merge`; see [Database Migrations](/docs/migrations)), repair the statement, or add the migration |
| Every feature flag is really wired | A switch claims a gate or UI surface that nothing reads, ships with the wrong default for its stage, or is missing a required field | [Feature switch lifecycle](/docs/feature-flags-lifecycle) |
| Configuration reference matches the code | You added, renamed or removed an environment-variable read | Run `python3 backend/scripts/export_config_reference.py` and commit `docs/CONFIGURATION.md` |
| Any Schema job | A migration fails on one of the three ways a database is built, or the ORM has a column no migration adds | Reproduce with [the schema checks](#schema-checks); [Database Migrations](/docs/migrations) has the rules |
| npm-audit, pip-audit or trivy-fs | A dependency has a known vulnerability with a fix available | Upgrade the package; Dependabot may already have a pull request open for it |
| Dependency review | Your pull request adds a dependency with a known vulnerability | Choose a fixed version |
| A job marked informational | Existing debt, or an engine hiccup | It doesn't block. Look at it anyway if your change touches that area. |

## Where in the code

| What | Where |
|---|---|
| Workflows | `.github/workflows/*.yml`; Dependabot in `.github/dependabot.yml` |
| Pytest settings and markers | `backend/pytest.ini` |
| Shared backend fixtures | `backend/tests/conftest.py` (`db_session`, `test_client`) |
| Files the required backend job runs by name | `backend/tests/ci-required-files.txt`, guarded by `backend/tests/test_ci_required_list.py` (entries exist, sorted, no duplicates, and the workflow still reads the list) |
| Guard tests | `backend/tests/test_alembic_revision_lengths.py`, `test_alembic_single_head.py`, `test_alembic_lineage.py`, `test_upgrade_presets.py`, `test_helm_backup.py`, `test_additive_migrations_mirror.py`, `test_feature_wiring.py` |
| Configuration reference generator | `backend/scripts/export_config_reference.py` |
| Schema tool | `backend/scripts/upgrade.py` (`upgrade`, `check`, `verify-schema`, `repair`, `current`, `heads`, `history`) |
| Vitest settings | `frontend/vite.config.ts` (`test` block) |
| Documentation checks | `frontend/src/components/docs/docsIntegrity.test.ts`, `mermaidDiagrams.test.ts`, `frontend/src/features/tour/tourAnchors.test.ts` |

## See also

- [Local Integration Testing](/docs/integration-testing) — the Postgres and FalkorDB suites the unit jobs leave out.
- [Database Migrations](/docs/migrations) — the rules a migration follows and what each Schema job proves.
- [Feature switch lifecycle](/docs/feature-flags-lifecycle) — what the wiring guard enforces.
- [Contributing](/docs/contributing) — the change workflow these checks sit in.
