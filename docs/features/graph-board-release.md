# The New Graph Canvas: Release Criteria

*For the maintainers and administrators who decide when the new Graph canvas stops being a
preview: what it was measured against, what gates a merge, how the pilot runs, what has to hold
before it becomes the default, and how to take it back.*

The new Graph canvas sits behind one switch, **The new Graph canvas** (`graphExplorerEnabled`),
which ships off. While it is off, Graph views open on the current Graph canvas, as before. What
readers get with it on is in the [guide](/guide/graph-board).

| Stage | Where | The switch |
|---|---|---|
| UAT | This release's branch, on a dev or UAT deployment of its own, before it merges | On |
| Merged | Every deployment, once the [UAT shakedown](#the-uat-shakedown) holds | Off |
| Pilot | The same dev or UAT deployment, from `main` | On |
| Graduated | Production | On by default, then the current Graph canvas retires |

The pilot needs a deployment of its own because a switch is one value for the whole deployment.
Nothing turns it on for some workspaces or some people only.

---

## Release order

1. **The way back ships first.** #720 ("A graph the new Graph board wrote stays published here")
   merges into `main` and ships in a release of its own. That release is the one to roll back to
   from this one ([Rollback](#rollback)).
2. **This release's branch goes to a dev or UAT deployment** whose previous build holds #720, with
   the switch on.
3. **The [UAT shakedown](#the-uat-shakedown) holds there.**
4. **This release merges, with the switch off.** Merging does more than add the canvas, whatever
   the switch says: every deployment moves to FalkorDB 4.22.6 on its next deploy, the fixes to the
   current Graph canvas apply to everyone, and the projector starts keeping the stored helpers on
   every graph the platform owns.
5. **The pilot carries on** on that deployment, from `main`.
6. **Graduation**, once its [criteria](#graduation-on-by-default-in-production) hold.

---

## What was measured

### In the browser

PS2's targets (`frontend/scripts/graph-budgets.json`), on the harness's production build with
40 ms of added latency, on a 4-vCPU container without a GPU. Ranges are over four runs.

| | Target | Measured | |
|---|---|---|---|
| First screen settled, p95 | 1.3 s | 1.17–1.25 s | Met |
| Go to an unloaded entity 20 / 30 levels down | 1.0 / 1.2 s | 0.19–0.30 / 0.14–0.31 s | Met |
| A page of 100 landing with 100,000 loaded | 12 ms | 1.1–1.2 ms | Met |
| Heap after garbage collection, 100,000 loaded | 450 MB | 163–164 MB | Met |
| Press → paint, p95, 100,000 loaded | 60 ms | 232–280 ms | Agreed miss |
| Longest task of a step, p95, 100,000 loaded | 80 ms | 98–141 ms | Agreed miss |
| Lines, the slowest projection, 100,000 loaded | 15 ms | 41.8–54.4 ms | Agreed miss |
| Pan, a frame at p95, 4,000 cards drawn | 16.7 ms | 50–66.7 ms | Agreed miss |
| Fit the board, 4,000 cards drawn | 150 ms | 286–367 ms | Agreed miss |

Every settled step of every scale fixture also passes the gates, which fail a run: no two cards
overlap, no entity is drawn twice, nothing drifts from its laid-out place, the heap stays under its
ceilings, and the board draws no more than its budget of 4,000 cards and what was kept beside it.

### On the back end, at 5 million entities

5,326,381 entities and 6,129,904 relationships on FalkorDB 4.22.6, with the stored helpers; one
reader, warm, p50 / p95 in ms (`backend/scripts/board_budgets.json`, `baseline5m`).

| The board's read | Target | Measured | |
|---|---|---|---|
| Top level: first page | 16 / 30 | 13.7 / 15.5 | Met; restated from 10 / 30 |
| Top level: at a cursor | 12 / 30 | 10.5 / 13.1 | Met; restated from 10 / 30 |
| Top level: one type | 10 / 30 | 10 / 12 | Met |
| A 300-child container's page | 8 / 20 | 14 / 123 | Agreed miss |
| A 100,000-child container: at a cursor | 19 / 35 | 16.2 / 20.5 | Met; restated from 12 / 35 |
| A 100,000-child container: at offset 50,000 | 15 / 45 | 13 / 24 | Met |
| A batch, 50 parents × 100 children | 700 / 910 | 564 / 611 | Met; restated from 60 / 150 |
| Ancestor chains for 1,000 entities, not cached | 30 / 90 | 89 / 101 | Agreed miss |
| The Types tab: counts; a type's page; a deep page | 5 / 15; 10 / 30; 10 / 30 | 2 / 5; 4 / 5; 4 / 4 | Met |
| Search by words: the exact count; inside a 100,000-entity folder | 150 / 400; 80 / 250 | 31,395 / 35,381; 23,969 / 25,897 | Agreed miss |
| Search: ancestor counts | 30 / 100 | 5 / 6 | Met |
| Memory the helpers add | +25% | +5.6% | Met |
| Eight readers within 3× of one | | 0.2–3 s at p95, behind searches | Agreed miss |

**Restated with the maintainer on 2026-12-09:**

- **The batch.** FalkorDB answers its statements in about 206 ms of the median 517 ms. The rest is
  the provider building up to 5,000 whole entities in Python. The target became the measured
  numbers plus about 15%.
- **The three small reads.** They miss only on a key whose helpers were just written for the first
  time. Loaded again from disk, the same key answered in 8.4, 5.5 and 11.5 ms. Their medians became
  the fresh numbers plus 15%, and the deployment guide asks for one restart of FalkorDB after the
  first backfill ([§7.5](/docs/falkordb-deployment#75-the-graph-boards-stored-helpers)).

### Agreed misses, and their follow-ups

None of these targets is lowered. Each miss was agreed with the maintainer, the browser's on
2026-12-10 and the back end's on 2026-12-09, and each has its follow-up. `graph-scale.mjs` prints a
browser miss as an agreed miss while it stays within the worst run agreed, and as MISSED past it.

| Miss | Why | Follow-up |
|---|---|---|
| Press → paint and the longest task, 100,000 loaded | They follow what is drawn, not what is loaded: at 1,300 cards drawn an open paints in 232 ms with 1,400 entities loaded and with 101,500 alike. The board's own steps take about 58 ms of it; React and the browser drawing the cards take the rest. | Open level in slices across frames, and fewer elements per card |
| The lines' slowest projection | It follows the roll-ups among what is drawn: 32.7 ms with 1,400 loaded and 31.8 ms with 101,500, at 1,300 drawn. | A tighter roll-up pass, or one per changed container |
| Pan and Fit with 4,000 cards drawn | The browser drawing thousands of cards far out. | Zoomed far out, draw the cards on one canvas layer instead of thousands of React cards |
| A 300-child page beside a lineage hub | One statement walks all 20,818 lineage relationships into a table on the page to keep the 7 that come from its siblings. | Walk each sibling's outgoing relationships instead |
| Ancestor chains not yet cached | Nearly all of it is FalkorDB walking up. Once read, chains are cached for 7 days and answer in 11 / 13 ms. | Trim the walk: drop the test against loops on every route, with a fallback for loops |
| Search by words | It reads every candidate's name, because FalkorDB's full-text index can't answer word starts exactly on its own. | The word list: each distinct word kept once, so the index answers a word start exactly |
| Eight readers | Each search by words holds one of FalkorDB's query threads for 20 s or more, so the board's other reads queue behind it; some searches are refused as busy. | The word list, or a limit on how many searches run at once on one graph |

---

## What gates a merge

The repository's branch protection decides which checks must pass. The workflows mark three jobs as
required; these are the names CI shows:

- **Frontend unit suite (required)**: the board's tests, its property tests (20 runs each), its
  accessibility tests with axe, and the documentation checks.
- **Backend connectivity + provider suite (required)**.
- **Versioned graph against Postgres + FalkorDB (import and export required)**.

Like every pull request, it also answers to Schema, Guards, the security scan and dependency
review.

**Ready to be required: Graph board at scale.** It fails on the gates above (overlaps, an entity
drawn twice, drift, the heap, the drawing budget) and on any timing past its CI ceiling: the larger
of the target and the worst of 24 CI runs plus 25% (`ci` in `frontend/scripts/graph-budgets.json`),
so it catches a regression on CI's runners rather than the misses above. It reports on every pull
request: one that changes none of what it measures passes at once and says so. It also runs
nightly from `main` once this release is merged.

**Reported, not blocking:**

- **Live FalkorDB pipeline (informational)**: the live tests against FalkorDB 4.22.6, the stored
  helpers' tests among them. Whether it becomes required is still the maintainer's call.
- **Full backend suite (informational)**, and **versioning-scale**: a versioned graph of millions,
  and the full-update round trip.
- **CodeQL**, whose findings appear as code-scanning alerts.

**Before a release, by hand:** the walk through the real app (`frontend/scripts/graph-live.mjs`),
the visual fixtures with axe (`npm run harness:graph`), and, when the back end's reads change, the
benchmark (`backend/scripts/bench_board_scale.py`). [Testing & CI](/docs/testing-and-ci) says how
to run each.

---

## The UAT shakedown

On the dev or UAT deployment, before this release merges:

1. **Back up FalkorDB** (a copy of its RDB). The upgrade to 4.22.6 is one way.
2. **Deploy this release's branch.** `INFO modules` shows `module:name=graph,ver=42206`. The
   deployment's FalkorDB stays on 4.22.6 from then on, even if the app goes back to `main`.
3. **The helpers' first fill.** Each versioned graph's watermark,
   `GET /api/v1/{ws_id}/versioning/graphs/{graph_id}/watermark`, answers `helpers.ready: true`,
   and `graphver_helpers_drift_total` stays at zero.
4. **One planned FalkorDB restart** after those first fills
   ([§7.5](/docs/falkordb-deployment#75-the-graph-boards-stored-helpers)). Then each Graph view's
   top level is whole on the new canvas, and its counts match the Context View's.
5. **Errors stay near zero** under **Administration → Telemetry → Errors**, in the row for **New
   Graph canvas**.
6. **Rehearse the way back:**
   - Deploy the release that holds #720, and publish a change to a versioned graph. Its watermark
     moves on (no "FalkorDB holds entities version history does not"), and the helpers' stamp on
     the graph's key reads ready and dirty:
     `GRAPH.QUERY <key> "MATCH (m:_GVHelperMeta) RETURN m.gxReady, m.gxDirty"` answers `true, true`.
   - Deploy this release's branch again. Its readers count live (`helpers.ready: false`) until the
     keeper's next look, at most `GRAPHVER_HELPERS_SCAN_SECS` later. Then `helpers.ready: true`,
     and the counts match the Context View's.

Rehearsed once on a local stack first, on FalkorDB 4.22.6: this release's build wrote the helpers;
a build of `main` holding #720 published a change, marking the stamp dirty while `gxCc` still
counted the old children; back on this release, readers counted live (3 children, not the stale 2)
until the keeper wrote the helpers whole, and the next change kept them exact.

---

## The pilot

The pilot runs on a dev or UAT deployment of its own, with **The new Graph canvas** switched on in
**Administration → Features**. Production keeps it off until every graduation criterion below
holds.

**Before it starts:**

1. The deployment runs this release, on FalkorDB 4.22.6.
2. Each versioned graph's helpers are written: `GET /api/v1/{ws_id}/versioning/graphs/{graph_id}/watermark`
   answers `helpers.ready: true`.
3. FalkorDB was restarted once after those first backfills
   ([§7.5](/docs/falkordb-deployment#75-the-graph-boards-stored-helpers)).

**Who:** people who use Graph views in their work, on their own graphs at their usual size, in the
Business view and in the Technical view. At least one of them works from the keyboard or with a
screen reader.

**What to watch, each week:**

- **Errors.** In **Administration → Telemetry**, under **Errors — what broke, and how often**, the
  row for **New Graph canvas**. Compare it with the opens of the deployment's Graph views over the
  same window: **Analytics → Content** lists each view's opens. For any window, the counts are also
  in `GET /api/v1/admin/telemetry/summary?days=14` (`clientErrors.bySurface`).
- **What the pilot users report.** Each issue gets a severity. P0: data lost or changed wrongly, or
  a Graph view that can't be used. P1: something that doesn't work, with no way round it.
- **The stored helpers.** `graphver_helpers_drift_total` and `falkordb_roots_read_live_total`
  should stay at zero. A drift count means something wrote a graph behind the projector's back; a
  live read of the top level means the server's FalkorDB version couldn't be read, or is one whose
  indexes lose their zeros on a reload.

**One pass with a screen reader**, NVDA on Windows or VoiceOver on macOS, over the keys in the
guide's [Use the keyboard](/guide/graph-board#use-the-keyboard): Tab into the board, the arrows,
Shift+F10 for a card's menu, T from the structure panel, a trace and its exit, and the messages the
board announces. The tests and axe check names, roles and focus; only a person can hear whether
what a screen reader says makes sense.

**Switching it off:** the same switch. Every open tab follows within about 90 seconds (a tab on
screen checks every 60 seconds, the server keeps the values for 30, and a tab in the background
checks as soon as it is shown again). Graph views then open on the current Graph canvas. Nothing
saved changes.

---

## Graduation: on by default in production

All four hold:

1. **Four weeks in the pilot** with no open P0 or P1 issue on the new canvas.
2. **Fewer than 1 error per 100 Graph view opens** on the new canvas, over the pilot's last two
   weeks.
3. **Accessibility holds:** the blockers and high items stay covered by their tests, and the
   screen-reader pass left nothing open at P0 or P1.
4. **Every follow-up is scheduled:** each agreed miss above and each known issue in the release
   notes has an owner and a date.

Then the switch is promoted as the [Feature Switch Lifecycle](/docs/feature-flags-lifecycle#promoting-it-to-active-ie-shipping-it)
sets out: stage `active`, on by default, and seeded on in `DEFAULT_FEATURES`. Its server gate
(`PUT /views/{view_id}/arrangement`) and the surfaces it declares (the canvas and its Arrange menu)
already read it. Later, once nobody needs the current Graph canvas, the switch ends as
[Ending one](/docs/feature-flags-lifecycle#ending-one) sets out, and the current canvas goes with
it.

---

## Rollback

- **Switch it off**, as above. Readers land on the current Graph canvas. A Graph view's default
  arrangement, saved from the new canvas, stays in the view and is read again if the switch comes
  back on.
- **The stored helpers stay, and stay correct.** The projector keeps them whatever the switch says,
  and every canvas reads them, not only the new one. To stop reading them, set
  `GRAPH_HELPERS_READS=0` on the API and restart it: every read then counts live.
- **Going back to an earlier release: only to one that holds #720.** That build leaves the stored
  helpers and their stamp alone, and marks the stamp dirty before it writes a graph the platform
  owns. When this release comes back, its readers count live until the keeper has written the
  helpers whole again. The [UAT shakedown](#the-uat-shakedown) rehearses it.
- **A release without #720** counts the stamp as an entity. Its first verify on each graph the
  platform owns holds that graph's changes back and, by default, rebuilds the graph in place, its
  reads on Postgres meanwhile. Its changes also remove the helpers from the entities they touch,
  while the stamp still reads ready. If a deployment went back that far anyway, mark each such
  graph's stamp dirty before this release comes back
  (`GRAPH.QUERY <key> "MATCH (m:_GVHelperMeta) SET m.gxDirty = true"`): its readers then count live
  until the keeper has written the helpers whole.
- **FalkorDB stays on 4.22.6.** The upgrade this release brings is one way: an RDB that 4.22.6
  wrote can't be loaded by 4.18. Take a backup before the upgrade; it is the only way back
  ([Upgrading to 4.22.6](/docs/falkordb-deployment#upgrading-to-4226-from-418-or-420-one-way)).
  A build of `main` going back runs on 4.22.6 too; the shakedown's rehearsal checks that.

---

## Where to next

- [The New Graph Canvas](/guide/graph-board): what readers see, and the keys.
- [Feature Switch Lifecycle](/docs/feature-flags-lifecycle): promoting a switch, and ending one.
- [Testing & CI](/docs/testing-and-ci): every check named here, and how to run it.
- [FalkorDB Deployment](/docs/falkordb-deployment#75-the-graph-boards-stored-helpers): the stored
  helpers, their backfill and the restart after it.
