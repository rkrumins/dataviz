# 03 · Branching, Commits & Merge — the engine

> **Audience & scope:** engineers working on the versioning core, and architects who want to know
> exactly how "git for graphs" behaves. This is the heart of the subsystem — the write paths, the
> 3-way merge, publish/fork/PR/rebase/revert, and the concurrency model. Everything here is served by
> `GraphVersioningService` in `backend/app/services/versioning/service.py` and the pure engines
> `merge.py` / `changeset.py` / `merkle.py`. Read [02 · Data Model](02-data-model.md) first for the
> tables; see the [README glossary](README.md) for terms used verbatim below.

**TL;DR.** A **draft** is a branch off `main`. You **stage** edits into a durable buffer, **checkpoint**
them into append-only version rows, then **publish** — a 3-way, *field-level* squash-merge onto `main`.
The same merge engine powers rebase ("pull latest"), a fork's Update from parent, and conflict
resolution; a fork's PR, once the fork is up to date, merges as a copy of its own changes. `main` advances
only under a per-graph advisory lock with a `commit_seq` retry, so concurrent writers never lose data.
An `update` is a **PATCH**, never a wholesale replace — the single most important correctness rule in
the system.

---

## 3.1 The model: graphs, branches, commits

A **graph** (`GraphORM`) is 1:1 with a data source. It always has a reserved `main` branch and an
append-only **commit** log per branch. `main_head_commit_seq` on the graph row is the authoritative
"where `main` is now" pointer.

`create_graph` (`service.py:164`) provisions the whole skeleton in one transaction: the graph row
(`main_head_commit_seq=1`), a `main` `BranchORM`, an **empty `genesis` commit** at `commit_seq=1`
carrying `MerkleTree.build({}).root`, and a `ProjectionStateORM(projected=0, target=1)` (`service.py:205-224`).

```mermaid
erDiagram
    GRAPH ||--o{ BRANCH : has
    BRANCH ||--o{ COMMIT : "append-only log (per branch)"
    COMMIT ||--o{ NODE_VERSION : writes
    COMMIT ||--o{ EDGE_VERSION : writes
    BRANCH ||--o{ ENTITY_HEAD : "mutable latest-pointer"
    GRAPH {
        text kind "manual|authoritative|hybrid|blank"
        bigint main_head_commit_seq
        text fork_parent_graph_id "CoW"
    }
    BRANCH {
        text kind "main|draft|fork_draft"
        bigint base_commit_seq "main seq branched from"
        text originating_view_id "branch-per-view"
    }
    COMMIT {
        bigint commit_seq "monotonic per branch"
        text kind "genesis|edit|checkpoint|pull|squash_publish|import|sync|revert|restore"
        json contributors "distinct actors (squash)"
        json source_commit_ids "drafts folded (squash)"
    }
```

**Commit kinds** (checked by `ck_commits_kind`, see [02 · Data Model](02-data-model.md)):

| kind | Written by | On branch |
|------|-----------|-----------|
| `genesis` | `create_graph`, `fork_graph` (fork point) | `main` |
| `edit` | `apply_ops` (a canvas save, each window of a file import, a write straight to `main`), and `checkpoint` for a branch's first commit | any |
| `checkpoint` | `checkpoint` | draft |
| `pull` | `rebase_draft` — records the upstream commits folded in (§3.7) | draft |
| `squash_publish` | `publish` / `merge_mr` / `merge_pr` | `main` |
| `import` | `bulk_ingest` / `enable_versioning` | `main` |
| `sync` | `sync_ingest` (authoritative re-sync — see [10](10-authoritative-sources-datahub-openmetadata.md)) | `main` |
| `revert` | `revert_commit` | `main` |
| `restore` | `restore_to_commit` — `main` set back to an earlier commit's state, recording that commit in `source_commit_ids` | `main` |
| `sync_parent` | `update_fork_from_parent` — a fork takes its parent's newer changes; with a `fork_bases` row, and written with no rows too ([17](17-forks-and-residency.md) §8) | a fork's `main` |

> **`ck_commits_kind` is WIDEN-ONLY.** Never drop a value from the allow-list: a kind already written to
> a live table makes the constraint unaddable and wedges the whole upgrade chain. `pull` was added by
> `20260714_1600_pull_kind`, enumerating every prior kind alongside it; `sync_parent` by
> `20261101_1000_gv_fork_sync`, which keeps every kind the check allows already.

> **Invariant.** Version tables are **append-only**; a commit never rewrites history. "Latest" is
> resolved through the mutable `entity_heads` pointer, so the high-cardinality tables never churn
> (see [02 · Data Model](02-data-model.md)).

---

## 3.2 Opening a draft

`open_draft` (`service.py:686`) inserts a `draft` `BranchORM` whose `base_commit_seq` is the graph's
current `main_head_commit_seq` — the point the draft is "branched from." A draft is **per-user** by
default (`owner`); `shared=True` opens a collaborative draft whose checkpoints field-merge concurrent
editors instead of clobbering (§3.13). A private draft is written only by its owner, a shared one by
its editors and maintainers, and a draft is read only by the people it is for (§3.15). A draft is not
opened on a graph whose editing is paused (409 `graph_not_writable`, §3.15). A graph in the trash is
not found (404), and one trashed while the request runs answers 409 `graph_not_writable` with
`state: "trashed"`.

**Branch-per-view.** A draft carries an `originating_view_id` so each Context View gets its *own*
isolated draft on the same data source. `resolve_graph` (`service.py:5100`) is the UI's boot lookup —
data source → graph + the caller's editing draft. Its resolution rules matter:

- No `originating_view_id` → the owner's most-recent open draft (legacy behavior).
- With a view → prefer *this view's* draft; else **claim-if-null**: adopt a legacy
  `originating_view_id IS NULL` draft for this view — **but only on a write-intent resolve**
  (`open_draft_if_absent=True`). A plain read *sees* the null draft without mutating it, so two
  concurrent reads from different views can't race to claim the same draft (`service.py:5123-5146`).

```mermaid
stateDiagram-v2
    [*] --> open : open_draft (base = main head)
    open --> open : stage_changes → checkpoint (draft commits)
    open --> open : rebase_draft (pull latest main)
    open --> merged : publish / merge_mr in the request (under _lock_graph)
    open --> publishing : a large publish or merge is queued as a job
    publishing --> merged : the job's squash lands on main
    publishing --> open : the job is refused or fails (release_publishing)
    open --> abandoned : abandon_draft / idle-TTL sweep (see §3.15)
    merged --> [*]
    abandoned --> [*]
    note right of publishing
        Closed to every writer but its job:
        a save answers 409 branch_closed.
        A draft behind people's changes,
        or automation's on what it changes,
        is refused with NotUpToDate (409)
        until it pulls the latest main (§3.6).
    end note
```

A publish or merge that changes more than `GRAPHVER_SYNC_PUBLISH_MAX_CHANGES` entities answers 202
and runs as a job; `create_publish_job` (`import_export/service.py`) sets the draft `publishing`,
and the job hands it back `open` at once when it is refused (any answer the route would have given).
Any other ending (an unexpected error, a lost lease, a timeout) is reopened by `release_publishing`
(`service.py:1787`) on the transfer lane's reap loop, about every 60 s.

---

## 3.3 The two write paths

There are two ways an edit becomes a commit. Both converge on `_write_deltas` (append version rows +
upsert `entity_heads`), and both enforce the same ontology + integrity gates ([05 · Ontology](05-ontology-governance.md)).

### (a) Staged path — `stage → checkpoint` (drafts)

`stage_changes` (`service.py:365`) bulk-appends ops to the durable `working_changes` buffer. Each op is
`{ref?, op, entity_kind, entity_id?, payload, change_reason?}`; a `create` without an `entity_id` gets
a minted ULID, returned in `{ref: entity_id}` so the client can reconcile. For every non-`create` op it
records `base_content_hash = _effective_head_hash(...)` — the **OCC token** capturing what the edit was
made against (`service.py:415-419`).

`checkpoint` (`service.py:457`) folds the buffer into a commit. It is a thin `_retry_seq` wrapper around
`_checkpoint_once` (`service.py:481`):

1. Load uncommitted `working_changes` ordered by `seq`; nothing staged → return `None`.
2. Compose the **base state** for just the touched entities, fork-aware (`_current_values`; a fork's
   `main` reads its parent's for what it has no row of, §3.8).
3. **Fold** — a private draft calls `changeset.materialize(base, ops)`; a **shared** draft calls
   `_fold_shared`, which 3-way-merges per collaborator against each edit's staged ancestor and raises
   `MergeConflict` on a same-field clash unless `resolutions` settle it (`service.py:529-550`).
4. **Cascade** deleted nodes to their containment subtree + incident edges so a checkpoint can't orphan
   descendants or dangle edges (`service.py:552-568`; §3.10).
5. `net_delta(base, head)` squashes to the minimal delta (`changeset.py:75`).
6. **Rich ontology gate** — the *authoritative* check for staged edits (`service.py:571-594`; [05](05-ontology-governance.md)).
7. Write one `checkpoint` commit (or `edit` if it's the branch's first), `_write_deltas`, compute the
   `merkle_root`, and mark each working change `committed_into_commit_id` (`service.py:596-621`).

> **Invariant.** Publish/merge read the draft's *committed* heads. So `publish`/`merge_mr` first call
> `_flush_pending_changes` (`service.py:624`) to auto-checkpoint anything staged-but-uncommitted —
> otherwise a draft that staged edits but never checkpointed would publish an **empty delta** and
> silently drop them.

### (b) Direct path — `apply_ops` (default on `main`)

`apply_ops` (`service.py:3936`) applies create/update/delete ops as **one audited commit** with no draft
round-trip — the "versioned write" primitive behind provider write-through ([04 · Providers](04-projection-and-cache.md)).
It is **O(ops), not O(graph)**: it resolves only the affected entities' current values, cascades node
deletes over a bounded degree query, and checks referential integrity only for the edges it writes
(`service.py:3948-3951`). It is `_retry_seq`-wrapped so concurrent writers to a branch retry on the
`commit_seq` collision.

### `update` = field-level PATCH — the correctness keystone

> **Decision.** An `update` op **patches** the entity's current payload; it does **not** replace it.
> `changeset.materialize` merges the op payload onto the current value, preserving fields it doesn't
> mention (`changeset.py:68-71`); `_apply_ops_once` does the same via `_patch_payload`.

This is not a nicety — it fixes a severe **merge-time data-loss** bug. The canvas sends *partial* update
payloads (only the edited fields). A wholesale replace stored `displayName=None, properties=null`,
which stayed invisible on the draft (the read overlay still had the base row) and only surfaced when a
publish/merge projected the truncated entity onto `main` — nodes rendering their URN instead of a name,
junk properties. `create` still replaces wholesale; `delete` still tombstones; full-payload callers are
unaffected (`changeset.py:50-72`). Regression: `test_changeset_materialize.py`. The full root-cause
narrative lives in [`../VERSIONING_DRAFTS_LINEAGE_AND_MERGE.md`](../VERSIONING_DRAFTS_LINEAGE_AND_MERGE.md) §3.3.

> **Invariant (empty-payload chokepoint).** A degenerate `{}` payload is treated as a **tombstone**, never
> a live entity, at the universal write chokepoint `net_delta` (`changeset.py:85-104`) — an identity-less
> `{}` node would otherwise fail `GraphNode` validation on read.

---

## 3.4 State composition & reads

Every read, merge, and diff composes from a small set of primitives. Understanding them explains the
system's scale story ([09 · Scale](09-scale-limits-and-roadmap.md)).

| Primitive | `service.py` | What it returns | Cost |
|-----------|--------------|-----------------|------|
| `_state_as_of(graph, branch, seq)` | `4310` | full branch state at a seq | **O(live state)**, two-phase |
| `_composed_state(graph, branch)` | ~`3363` | current state (main, or main@branch-point ⊕ draft's own) | O(state) |
| `_values_at(graph, branch, ids, seq)` | ~`4369` | latest value of *a bounded id set* at a seq | **O(ids)** |
| `_current_values(graph, branch, ids)` | ~`4391` | current value of a bounded id set | O(ids) |
| `_branch_own_payloads(graph, branch)` | ~`3433` | only entities this branch itself changed ("ours") | O(delta) |

> **Decision (two-phase `_state_as_of`).** Reconstructing state is **O(live state), not O(history)**
> (`service.py:4310-4322`). Phase 1 picks each entity's winning version with a narrow
> `DISTINCT ON (entity_id)` over `ix_*_entity_hist` selecting only `(entity_id, version_id, op)` — payloads
> never enter the sort, superseded versions are never transferred. Phase 2 point-fetches payloads for the
> **live winners only** (deletes skip payload I/O). Fork mains recursively seed from the parent at the fork
> point, copying no rows. Equivalence at every seq is proven by `test_versioning_state_reconstruction.py`.

The bounded primitives (`_values_at`, `_compute_merge_bounded`, revert's window) exist specifically so
the hot write paths never pay the whole-branch `_state_as_of` cost inside a lock. They read through a
fork the same way, for the ids asked: a fork's `main` at a seq is its own rows, then its parent's `main`
at the fork point (`_layers`, up a fork of a fork too), and the incident-edge lookup a cascade makes
includes the parent's rows.

---

## 3.5 The 3-way field-level merge engine

One pure-stdlib engine (`merge.py`, no DB imports) serves **four** call sites: shared-draft checkpoint,
rebase, draft→main squash, and fork PR. `three_way_merge(base, ours, theirs, set_fields)` (`merge.py:91`)
dispatches **by shape** because a naïve field merge that treated nested objects/arrays atomically would
destroy them:

```mermaid
flowchart TD
    A["three_way_merge(base, ours, theirs)"] --> B{ours or theirs None?}
    B -->|both None| G["gone (tombstone)"]
    B -->|one None| C{surviving == base?}
    C -->|yes| G2["honor the delete"]
    C -->|no| D["delete/modify CONFLICT<br/>(keep modified tentatively)"]
    B -->|both present| E["recurse per field: _merge_value"]
    E --> F{"ov == tv?"}
    F -->|identical change| K1["keep it"]
    F -->|"ov == base"| K2["take theirs"]
    F -->|"tv == base"| K3["take ours"]
    F -->|both changed differently| H{field type}
    H -->|set field, e.g. tags| S["commutative union/removal — never conflicts"]
    H -->|nested dict| R["recurse into the object"]
    H -->|scalar / opaque array| X["field CONFLICT (ours-biased tentative)"]
```

Field removal is modeled as a change to a `MISSING` sentinel (`merge.py:41-55`), so delete/modify falls
out of the same rules. `MergeOutcome.merged` is always a best-effort ours-biased value so the UI has
something to render; `conflicts` is the authoritative list the caller must resolve before committing
(`merge.py:71-85`).

**Worked example** (`merge.py` self-test, `:202-256`):

| base | ours | theirs | result | conflict? |
|------|------|--------|--------|-----------|
| `{a:1, b:2}` | `{a:1, b:2, c:3}` | `{a:1, b:9}` | `{a:1, b:9, c:3}` | no (disjoint fields) |
| `{a:1}` | `{a:2}` | `{a:3}` | tentative `{a:2}` | **yes** (`path=("a",)`) |
| `{p:{x:1,y:1}}` | `{p:{x:2,y:1}}` | `{p:{x:1,y:3}}` | `{p:{x:2,y:3}}` | no (nested auto-merge) |
| `{tags:[a,b]}` | `{tags:[a,b,c]}` | `{tags:[a,d]}` | `{tags:[a,c,d]}` | no (set union) |
| `{a:1}` | `None` (deleted) | `{a:2}` | tentative `{a:2}` | **yes** (`delete/modify`) |

**Set fields** are opt-in via `set_fields` (config `SET_FIELDS`, default `{"tags"}` — [02 · Config](02-data-model.md)).
Adds from either side apply, removals from either side apply, never a conflict (`merge.py:165-172`).

**Cross-entity integrity.** Per-entity merge structurally cannot catch "main added edge E→N while the
draft tombstoned N" — E and N are different entities. `find_dangling_edges(live_node_ids, edges)`
(`merge.py:182`) runs over the merged result to surface those before publish.

---

## 3.6 Publish & squash

`publish` (`service.py:1133`) is the path without review; `merge_mr` (`service.py:2762`) is the
reviewed equivalent. Both flush pending edits, then run under `_retry_seq` + `_lock_graph`, then share the
squash body `_apply_draft_squash` (`service.py:1209`). Both need `workspace:datasource:publish` at the
route, and run the gates listed in §3.15 before any merge is computed.

```mermaid
sequenceDiagram
    participant C as Client
    participant P as publish()
    participant L as _lock_graph
    participant M as _compute_merge_bounded
    participant S as _apply_draft_squash
    participant DB as Postgres (main)
    C->>P: publish(draft, resolutions?)
    P->>P: _flush_pending_changes (auto-checkpoint)
    P->>L: pg_advisory_xact_lock(graph_id)
    P->>M: 3-way merge draft vs CURRENT main
    alt conflicts
        M-->>C: MergeConflict (resubmit with resolutions)
    else clean
        P->>S: merged_state, theirs
        S->>S: hydrate neighborhood, cascade incident edges, assert integrity
        S->>S: net_delta(theirs, merged) → deltas
        S->>S: re-gate ontology + edge integrity vs CURRENT main
        S->>DB: write squash_publish commit + version rows
        S->>DB: advance main head, merkle, mark draft merged+rebased
        S->>DB: projection_state.target = new_seq, projected = 0 (reseed)
        S-->>C: squash commit id
    end
```

Notable behaviors inside `_apply_draft_squash`:

- **Require-up-to-date (NOT auto-rebase), people first.** If people advanced `main` under the draft,
  publish and `merge_mr` **hard-block** with `NotUpToDate` (`reason: "people"`) — the user must pull
  latest (§3.7) first, so the diff that was reviewed is the diff that lands. Both gates read the draft's
  *live* `base_commit_seq` under `_lock_graph`, so `main` cannot advance between the check and the
  squash (`_require_landable`).

  The exception is a draft behind **automation alone**: service accounts, the platform, or any API
  key (`provenance.is_automation`). If none of it touched what the draft changes, or met it at an edge,
  the draft lands without a pull. Otherwise:
  - `reason: "overlap"` when automation changed what the draft changes;
  - `reason: "size"` when the draft is too large to land behind (`SQUASH_PAGED_ABOVE`).

  A connector committing every few minutes would otherwise block every person's publish until they
  pulled ([19 · Change streams](19-change-streams.md) §3.5). The queued publish job
  (`create_publish_job`) applies the same gate. A fork's main pulls whenever it moved.

  > **This chapter previously documented the opposite** ("auto-rebase-when-clean; `NotUpToDate` never
  > blocks here"). That was true once and is not any more. It matters because it puts **pulling on the
  > critical path** of every "someone merged before me" flow — which is why a pull that recorded nothing
  > (§3.7) and a PR whose `behind` flag never cleared were such damaging bugs.

- **PR resolution.** A squash of a branch **resolves every live PR raised from it** — status `merged`,
  `resulting_commit_id` = the squash (none when the squash changed nothing on `main`, which writes
  no commit: `_merged_unchanged`), and `merged_via` ∈ {`review`, `direct_publish`}. This lives in the
  shared squash body precisely so *both* entry points get it: a direct `publish` over an open review
  used to orphan that review, leaving a live PR pointing at a merged branch — unmergeable (it fails
  `_require_open`) yet still rendered as actionable, with an empty diff.
- **Attribution.** The squash carries `contributors` (distinct commit actors), `source_branch_id`,
  `source_commit_ids`, and `source_commit_count` (`service.py:744-760`) — this is what powers the "merged
  N commits" drill-down (§3.14).
- **Merge-time re-gates.** Ontology rules are resolved from the *current published* ontology and
  re-checked at merge time, so a draft opened before an ontology tightening can't merge violating creates
  (`service.py:769-790`). Edge integrity is re-checked against current `main` too, so two individually-clean
  drafts can't compose a two-parent or cyclic hierarchy (`service.py:791-803`; §3.11).
- **Head before merkle.** The head pointer + `main_head_commit_seq` advance *before* `_commit_merkle`, and
  the projection target is set to the new seq (`_finish_squash`). The projector then applies the
  publish's window incrementally. A publish no longer forces a full reseed (`projected_commit_seq=0`
  is set only by a rebuild, a repin or an eviction); see [04 · Projection](04-projection-and-cache.md).
- **Attribution per entity.** Each entity's version row on `main` names whoever edited it in the
  draft (`_editors`); the commit's actor is the publisher. Every commit also records `actor_kind`,
  `api_key_id` and `correlation_id`, and each one that advances `main` writes an activity event
  ([19 · Change streams](19-change-streams.md) §3.6).

---

## 3.7 Pull-latest / rebase

`rebase_draft` is the mirror of the squash, writing the merged result back into the **draft**. It
short-circuits if `base_commit_seq >= main_head` (`already_up_to_date`), runs the full `_compute_merge`,
returns `{clean: False, conflicts}` for the user to resolve, and on a clean rebase rewrites **only the
draft's own edits** to the merged result, advancing `base_commit_seq` to the current main head. Entities
the draft never touched come from the advanced base automatically. It is `_retry_seq`-wrapped like every
other commit-writing path. Proof: `test_versioning_rebase.py`.

> **A pull is a first-class commit (`kind = "pull"`).** It writes one **always** — even when the draft's
> own edits needed no rewriting. This is the fix to a real hole: the rebase deltas are computed over
> `own` (the entities the draft itself touched), so in the *ordinary* case — upstream work that doesn't
> collide with yours — the delta was empty and **no commit was written at all**. `base_commit_seq` simply
> moved, and the branch history showed a silent gap exactly where someone else's work arrived.
>
> The commit records **what came in**: `source_branch_id` = main, `source_commit_ids` /
> `source_commit_count` / `contributors` for the upstream commits folded in, and `stats` describing the
> incoming net change (plus `from_seq`/`to_seq`). Its *version rows* are still only the draft's own
> rebased edits — a draft must hold nothing but its own changed entities, which `_composed_state`
> depends on. **The commit row is the record; the version rows are the data.** A pull that rewrote
> nothing is a commit with no version rows, which is fine (genesis has none either).
>
> Because it carries `source_commit_ids`, the existing "merged N commits" drill-down
> (`squashed_commits`, which is kind-agnostic) renders a pull's provenance with no new code.

`rebase_draft` returns `{clean, conflicts, changes, incoming, base_commit_seq}`. **`changes` and
`incoming` are different things** and were previously conflated (only `changes` existed): `changes` is
how *your own* edits had to be rewritten to sit on the new base — usually nothing — while `incoming` is
what actually arrived from `main`. Reporting only the former is why the UI could never tell the user
what a pull had pulled.

---

## 3.8 Fork (copy-on-write) & pull requests

`fork_graph` creates a new graph whose `main` **inherits the parent's state without copying any rows** —
`fork_parent_graph_id` + `fork_base_commit_seq` are set, and the fork-point commit carries the Merkle root
the parent stored at its head (none when the parent is a fork itself; nothing is hashed). Divergence
accrues only as the fork's own commits; reads compose parent@fork-base ⊕ own — `_state_as_of` for a whole
state, the bounded reads for the ids a save, pull, preview, publish, revert, restore or diff touches
(§3.4) — so working on a fork of a graph of millions costs what changes in it. A fork has **no
FalkorDB graph of its own**: its `main` is read as a draft's is, through its root's published store
with its patch set laid over it, and the projector never projects it: see
[17 · Forks & Residency](17-forks-and-residency.md) §2 and §6.

A fork is also a data source of its own, in its parent's workspace, governed by its parent's
settings, and each of its commits reads its parent at a recorded base (`fork_bases`; the fork point
until the fork takes a newer one): see [17 · Forks & Residency](17-forks-and-residency.md).

Forking needs `workspace:datasource:manage`. It runs under the parent's `_lock_graph`, refuses a
parent with as many live forks as [Forks per graph](/guide/versioned-graph-settings#forks-maxpergraph)
allows it (its root's value, else its workspace's, else the platform's) with **409**
`fork_limit {limit}` (trashed forks do not count), and refuses a frozen parent with **409**
`graph_not_writable`. A fork is
deleted into the trash (`DELETE …/graphs/{forkId}`) and brought back (`POST …/graphs/{forkId}/restore`);
the reaper purges it once its workspace's [Restore deleted data sources
for](/guide/versioned-graph-settings#trash-restoredays) has passed, dropping a FalkorDB copy an earlier
release made of it if that copy is its own, never its parent's key. See
[06 · API Reference](06-api-reference.md) for the refusals.

```mermaid
flowchart LR
    subgraph Parent graph
      PM["main @ seq N"]
    end
    subgraph Fork graph
      FM["main (base = N, no rows copied)"]
      FC["+ own commits (divergence)"]
    end
    PM -. fork_base_commit_seq = N .-> FM
    FM --> FC
    PM -. "update_fork_from_parent (sync_parent + fork_bases row)" .-> FC
    FC -->|open_pr → _compute_fork_merge| PR{PR}
    PR -->|up to date, reviewers approve| MERGE["merge_pr → _squash_fork into parent main"]
    MERGE --> PM2["parent main @ head+1"]
```

`open_pr` opens a fork-main → parent-main PR; listed `reviewers` make approval a merge precondition.
A fork takes its parent's newer changes with **Update from parent** (`update_fork_from_parent`: one
`sync_parent` commit and a `fork_bases` row, the 3-way merge and its conflicts on the fork's side —
[17 · Forks & Residency](17-forks-and-residency.md) §8), and its PR merges only up to date with its
parent. `merge_pr` locks the parent, reads the PR again under the lock (a second merge of it is
refused), refuses a fork behind its parent (**409 `not_up_to_date`** `{reason: "parent_moved"}`),
and squashes the fork's own changes into the parent's `main` with the fork's contributors, through
the ontology and approval gates. One that changes nothing is recorded as merged by whom and when. A
large one merges as a `fork_merge` job (17 §9). `merge_mr` is the unified entry: it dispatches a fork
PR to `merge_pr` — with the parent's containment and ontology rules, as the fork route passes them —
and a draft→main MR through the shared squash body, enforcing the reviewer-approval gate
(`_require_approvals`) before the merge is computed. An approval counts until a content commit lands
on the draft after it (§3.15); a fork's `sync_parent` commit that wrote no rows is not one.

**The merge base.** A fork merges into its parent more than once, so like git it merges from the last
merged commit: each merge records the fork's head it took (`merge_requests.merged_source_seq`), and the
next PR's base is the fork's `main` there (`_fork_merge_base`), else the fork point. Update from parent
does not move it: an edit made before an update is still proposed after it. A change the parent took
and then undid is not proposed again, and a field only the parent changed since is no conflict.

**What a fork merge reads.** Nothing is merged at the merge: the fork settled its parent's changes when
it updated. `_compute_fork_merge` takes the fork's own changes since the base — its rows in
`(merge base, head]` (`_own_window`), never the parent's window — each the fork's value at its head
against the parent's at the base the fork agrees with (`_fork_agreed_base`: the base it reads, past
the squashes of its own reviews; the parent's head, once it is up to date), every difference a
change. Around it, `_fork_merge_neighborhood` adds what the cascade and integrity guards reason about,
as the parent has it there: its live edges on each node the review deletes, and the ends of every
live edge it writes, deleted ones too. The preview, the diff and its summary run the same
(`_fork_merge`), so they count what the merge writes. The merge itself (`_squash_fork`) plans it from
content hashes and copies the rows from the fork's version rows inside Postgres, as a draft's narrow
squash does, a page at a time past `GRAPHVER_SQUASH_PAGED_ABOVE`. Opening, previewing, diffing and
merging a fork's PR therefore costs what the fork changed, never the graph. Proof:
`test_versioning_fork.py`, `test_versioning_fork_merge.py`, `test_versioning_fork_bounded.py`,
`test_versioning_pr_gate.py`, `test_versioning_draft_mr.py`, `test_fork_merge_up_to_date.py`,
`test_fork_sync_property.py`.

### Invariant — ONE LIVE PR PER SOURCE BRANCH

A PR points at a source **branch**, and its diff is computed **live from that branch at read time**,
never snapshotted. Two consequences that are easy to get backwards:

1. **Commits made after a PR is raised are already in it.** You do not open a new PR to carry new work;
   you just push to the branch. The review updates itself.
2. **A pull does not stale a PR.** Rebasing the branch is reflected in the PR immediately, and clears its
   `behind` gate.

Therefore a second PR from the same branch would be a **duplicate of the first, not a new proposal** —
and merging either marks the branch `merged`, at which point the sibling is unmergeable (it fails
`_require_open`) while the UI still lists it as actionable. Nothing enforced this: no DB constraint, no
service check, no UI check.

It is now enforced in three places, and all three are needed:

| Layer | Mechanism | Why |
|---|---|---|
| DB | `uq_mr_live_source_branch` — partial unique index on `source_branch_id` `WHERE status NOT IN ('merged','closed')` | The real enforcement. Closes the race where two concurrent openers both pass the service check. |
| Service | `_assert_no_live_pr` → `PullRequestExists(pr_id)` → **409** `pull_request_exists` | Produces a *useful* error carrying the existing `prId`, instead of an opaque `IntegrityError`. |
| UI | `CommitDialog` shows the open review and offers **View review** | Turns a dead end into a way forward. |

`behind` / `behind_by` on a PR are computed from the **live source branch's** `base_commit_seq`, *never*
from the frozen `pr.base_commit_seq` (which records only where the PR started). Reading the frozen value
left a pulled draft reporting `behind: true` forever — and since the UI swaps Merge for "Pull latest" on
that flag, the PR **could never be merged**, while `merge_mr`'s own gate (which reads the live value)
would have accepted it. Regression: `test_versioning_draft_mr.py` §C2.

---

## 3.9 Revert

`revert_commit` applies the inverse of a published `main` commit as a new `revert`
commit — restoring every entity that commit touched to its **pre-commit** value. It is **bounded**: it reads
only the touched window at `k-1`, `k`, and head via `_values_at` (a fork's through its parent). It is
**conflict-guarded**: if a later commit also
changed one of those entities (`content_hash(cur) != content_hash(after)`), it raises `MergeConflict`
rather than silently clobbering (`service.py:1014-1020`). No data is ever lost — pre-commit payloads live
in history. The operator CLI `backend/scripts/repair_revert_commit.py` wraps this for damaged-graph repair.
Proof: `test_versioning_revert.py`, `test_repair_revert_commit.py`.

---

## 3.10 Cascade-delete

Deleting a node cascades to its containment subtree **and** all incident edges, on every write path, so a
commit can never orphan descendants or leave a dangling edge. The DB-backed `_cascade_deletes`
(`service.py:~4480`) is **shared-child-safe**: a descendant with multiple containment parents is deleted
only when *all* of them are in the delete set. The same traversal backs the read-only `delete_impact`
preview, so the UI's "this will remove N entities" matches the commit exactly. A `_CASCADE_MAX_NODES =
1_000_000` cap bounds a pathological subtree.

---

## 3.11 Structural edge integrity

`_validate_edge_integrity` (`service.py:2245`) enforces three structural invariants for a batch of edge
**creates**, evaluated against live state with the batch's deletes subtracted and its other creates
overlaid:

1. **(a) duplicate** — no second edge with the same `(source, target, type)` (`service.py:2273-2281`).
2. **(b) second containment parent** — a node may not gain a 2nd containment parent; the message steers
   the user to "Move to" (`service.py:2282-2293`).
3. **(c) containment cycle** — a new parent→child edge that makes the child an effective-post-batch
   ancestor of the parent is rejected; a self-loop too. Overlaying the batch admits a legitimate
   one-commit restructure (delete P→C + create C→P) while catching a cycle built entirely inside one
   batch (`service.py:2294-2330`, bounded to 64 hops).

Because it runs on **both** the write path (`_apply_ops_once`) and the merge path (`_apply_draft_squash`),
an invariant no single commit can violate can't be composed onto `main` by merging two clean drafts
either. Proof: `test_versioning_edge_integrity.py` (10 cases).

---

## 3.12 Merkle: history, diff & integrity

Each commit carries a `merkle_root` — a tamper-evident fingerprint of the whole graph state at that
commit — and the tree also enables **O(changed)** diff/history instead of rescanning the graph.

`merkle.py` is a fixed 16-way trie of depth `config.MERKLE_DEPTH` (default 4 → 16⁴ = 65,536 leaf
buckets). A leaf's hash covers its sorted `(entity_id, content_hash)` pairs; an internal node hashes its
16 children; `content_hash(None)` is a distinct tombstone hash so "deleted" differs from "never existed"
(`merkle.py:57-65`). `MerkleTree.apply` is **copy-on-write**: only buckets on the path to a changed entity
are recomputed, untouched subtree hashes shared by value (`merkle.py:123-148`). Tree-diff walks top-down,
pruning equal subtrees (`merkle.py:150-176`).

`merkle_store.py` persists this incrementally for a **non-fork `main`**: `commit_tree` recomputes only the
changed buckets and bubbles to the root (O(changed · depth)), writing **only changed-path rows**;
unchanged subtrees are inherited via the as-of index `(graph_id, branch_id, path, commit_seq)`
(`merkle_store.py:42-107`). `_commit_merkle` uses this store for non-fork mains. A draft's commits and a
fork's carry no root: only a non-fork `main`'s tree is read (the projector's diff), and a fork's would be
built from its whole composed state on every commit. A fork's fork-point commit copies the root its parent
stored at the fork point.

> **Limitation.** Cross-branch incremental Merkle is not built, so a fork has no fingerprint of its own
> after its fork point. Hash algorithm and depth are
> **immutable-after-data** ([02 · Config](02-data-model.md)); blake3 fails fast rather than silently
> downgrading. Proof: `test_versioning_merkle.py`.

---

## 3.13 Concurrency model

Four mechanisms keep concurrent writers correct without a global lock.

```mermaid
flowchart TD
    W1["Writer A: publish/merge/revert"] --> L["_lock_graph: pg_advisory_xact_lock(hashtext graph_id)"]
    W2["Writer B: same graph"] -. blocks until A commits .-> L
    L --> R["read CURRENT main head, compute merge"]
    R --> C["INSERT commit at next commit_seq"]
    C --> U{"uq_commits_branch_seq collision?"}
    U -->|no| Done["commit"]
    U -->|yes| Retry["_retry_seq: re-run whole thunk vs new head (backoff)"]
    Retry --> R
```

1. **Advisory lock.** `_lock_graph` (`service.py:6636`) takes a transaction-scoped
   `pg_advisory_xact_lock(hashtext(graph_id))` **before** reading `main` head, so the merge composes
   against current main. Different graphs never contend — no cross-graph latency. Wraps every write that
   advances `main`: publish, merge_mr, merge_pr, revert, restore, sync, bulk import through the API, and
   `apply_ops` on `main`. Every lock here is waited on for at most `GRAPHVER_GRAPH_LOCK_TIMEOUT_MS`
   (default 5000) through `_bounded_lock`; a wait that runs out is `LockBusy`.
2. **`commit_seq` retry.** `_retry_seq` (`service.py:6587`) re-runs the whole thunk — which re-fetches
   state and recomputes against the *current* head — on a `uq_commits_branch_seq` `IntegrityError` (or a
   head-CAS miss, §4 below, or a `LockBusy`), up to `COMMIT_MAX_RETRIES` (5) with full-jitter backoff
   capped at 2 s, else `ContentionExhausted`, answered as **503** `lock_busy` with `Retry-After`. For the
   **lock-holding** paths (publish/merge/rebase) this closes the read-stale-then-write race outright,
   because state is read *under* the lock, so any intervening commit forces the seq collision. Wraps
   checkpoint, publish, merge_mr, merge_pr, apply_ops.
3. **OCC, three ways.** (a) Direct-edit `base_version` token → a 3-way merge in `_apply_ops_once` turns a
   stale same-field edit into a conflict, not an overwrite. (b) Shared-draft staged `base_content_hash` →
   `_fold_shared` merges each edit against the value it was staged against. (c) Sync base-snapshot 3-way in
   `sync_ingest` ([10](10-authoritative-sources-datahub-openmetadata.md)). Proof:
   `test_versioning_occ_concurrency.py`, `test_versioning_shared.py`.
4. **Per-entity head compare-and-swap** (`_write_deltas(occ_guard=True)`). `apply_ops` (interactive
   canvas / provider write-through / import) holds `_lock_graph` on `main`; on a draft it takes no graph
   lock, but the graph's lifecycle key shared and the draft's row lock (`FOR NO KEY UPDATE`,
   `_lock_branch`, `service.py:6669`), which every writer of that draft — stage, checkpoint, pull, claim,
   abandon — also takes, so one draft's writers take turns. The CAS is the guard beneath those locks: a
   writer's state read and its `commit_seq` allocation are separate statements, and a same-branch commit
   that landed *between* them would get a non-colliding next seq and (with only §2) silently overwrite the
   other writer's entity from stale state. Closed by a CAS on the mutable head pointer: the `entity_heads` upsert
   advances an entity only if its `content_hash` is still the pre-image this commit read
   (`content_hash == prev`, empty-state/tombstone-aware so a legit delete→re-create resurrects while a
   concurrent *live* create misses). A head that missed is read back once: if its version, as jsonb gives it
   back, still hashes to the pre-image, the commit read what it holds, only spelled differently (`1e16`
   reads back as `10000000000000000`, `-0.0` as `0.0`), and it is swapped again at the hash it stores
   (`test_jsonb_number_spellings.py`). A miss updates 0 rows → `_StaleHead` → `_retry_seq` re-runs against
   fresh state (auto-rebase; a genuine same-field clash then surfaces as `MergeConflict` via §3a). Because
   version rows are **append-only**, the head pointer is the *only* contended resource, so guarding just its
   transition makes same-branch concurrent writes **lose-free without serializing the graph** — two writers
   on different entities never contend. Proof: `test_versioning_lost_update.py` (forces the exact
   read-stale-then-write interleaving and asserts no lost update).

---

## 3.14 Attribution & history drill-down

Because a squash folds many draft commits into one, attribution is preserved on the `squash_publish`
commit: `contributors` (distinct actors), `source_branch_id`, `source_commit_ids`, `source_commit_count`.
`squashed_commits` reads `source_commit_ids` back to render the "merged N commits" drill-down; `commit_log`
supports a `published_only` view that returns only the `main` timeline attributed to a view (its
squash-publishes + shared genesis/import/revert events), which is byte-identical to "whole graph" for a
single-view data source. `entity_history` returns one entity's full revision timeline across branches.
These read APIs are documented in [06 · API Reference](06-api-reference.md) and surfaced by the UI in
[07 · Frontend](07-frontend-integration.md).

---

## 3.15 Who may write: drafts, publish, approvals and frozen graphs

The routes check workspace permissions (`requires(...)`); the service checks who may touch a given draft
(`_require_edit`, `_require_manage`, `_require_publish`, `service.py:5499-5520`) and whether the graph
takes writes at all (`_assert_writable`, `service.py:634`). [13 · Access & Review](13-access-and-review.md)
is the fuller design; this section is what ships.

### Draft visibility and write rules

A draft is **public** or **private** (`branches.visibility`); it opens at the level asked for, else
where its data source's drafts and reviews policy says ([New drafts
start](/guide/versioned-graph-settings#drafts-defaultvisibility) and [Draft levels allowed](/guide/versioned-graph-settings#drafts-levels), as
they resolve for its graph, `drafts_policy`; a level
the policy rules out is 409 `private_drafts_disabled` / `public_drafts_disabled`). Its owner is an
implicit maintainer; its members hold `viewer`, `editor` or `maintainer`, directly or through a group
(`_branch_role`), at either level. `is_shared` means "has members".

| Action | Public draft | Private draft |
|---|---|---|
| Read (state, diffs, commit log, history, freshness, members, exports, a `?branchId=` graph read) | everyone with `workspace:datasource:read` | owner, members, the author or a requested reviewer of any PR raised from it |
| Write: save, stage, checkpoint, pull, import, open a merge request | everyone with `workspace:datasource:manage` | owner, editors, maintainers |
| Publish it directly | owner, maintainers (and publish, and the policy) | the same |
| Abandon, rename, add or remove members, change its level | owner, maintainers | the same |
| Hand it on | owner; a workspace admin once its owner left | the same |

- Anyone else gets **403** `{type: "access_denied", code: "not_draft_owner", branchId, owner}` on a
  draft with no members, and **403** `{…, code: "not_owner_or_member", required: "editor" |
  "maintainer"}` on one with members — but only if they may read it; otherwise the write is a **404**
  too, as for a branch that does not exist (`_unknown_unless_readable`). Managing the workspace opens no
  private draft.
- Every branch carries `access` `{canRead, canWrite, canManage}` for its reader, computed from the role
  already loaded (`_access`), so a client renders the server's decision.
- A draft the caller may not read answers **404** (`_branch_readable`; `_readable_draft_clause` is the
  same rule in SQL, for lists).
- A deleted group grants nothing. When a group row could decide and the groups cannot be looked up, the
  answer is **503** `groups_unavailable`, never a refusal.
- **Nobody's staged work is lost to a change of who writes a draft.** Making a draft private, removing a
  member, lowering one to viewer, or handing a draft on without keeping its previous owner first commits
  what each person losing write access staged, under their own name, in the order they staged it
  (`_settled_change`, `checkpoint(only_actor=…)`), then re-checks under the draft's lock (three rounds,
  then 503 `lock_busy`). Edits that clash with the draft leave everything as it was: **409**
  `staged_changes_unsaved {actors}`. `…/visibility-impact` says beforehand whose edits will be saved.
- At every checkpoint — so at every publish and merge too, which fold pending edits through one — edits
  staged by someone who may no longer write the draft another way (they left a group) are withdrawn, not
  folded in.
- Merging a review does not check the merger's role on the draft: the merger needs
  `workspace:datasource:manage` and `workspace:datasource:publish` at the route, not ownership of or
  membership in the draft — and, where the policy has someone else merge, not to have opened it.
- The idle-draft sweep (`sweep_idle_drafts`) abandons an open draft idle past its workspace's
  [Close idle drafts after](/guide/versioned-graph-settings#drafts-idleclosedays), but not one with a live PR or
  staged edits, nor one on a graph that is deleted, not live, or was unfrozen within the TTL.
- Draft retention (`prune_closed_drafts`, the same sweep): a draft merged or abandoned longer ago than
  its workspace's [Keep closed drafts' changes for](/guide/versioned-graph-settings#drafts-keepcloseddays) has its
  changes removed: its heads,
  staged edits, integrity tree and versions. As with a squash-merged Git branch, the merge commit on
  `main` holds what it changed (the publish copied its rows there), and the draft's own commits remain
  as records. The draft's record stays: the branch (`prunedAt`), its members, its commits and its
  review.
  - A read of its changes is **410 `draft_pruned`**: its diff, state, change list, commits' diffs, an
    export of it, a closed review's Files changed. It is never shown as an empty diff.
  - A merged review's Files changed is its squash commit's, removed or not.
  - Kept as long as something may still need the rows: a live review (an abandoned draft's review
    stays open until it is closed), a pending or running job, or a graph that is deleted, not live, or
    was unfrozen within the window.
  - Removed in windows, each its own transaction, for at most 5 minutes a sweep; a removal cut off
    is finished first by the next sweep.
  - So an idle draft is abandoned once the first window has passed, and its changes go once the
    second has passed after that.
  - Each sweep reads every workspace's two windows once (`settings.effective.by_workspace`) and
    sweeps each workspace's graphs by its own. While the settings can't be read, it closes and
    removes nothing.

### Publish permission

Advancing `main` needs `workspace:datasource:publish` on top of manage: publish, PR and merge-request
merge, revert, restore, sync and `/graph/resync` (and freeze and unfreeze, below). A person without it
gets **403** `{error: "missing_permission", permission: "workspace:datasource:publish", …}` from the
route gate. A person's direct write to a versioned graph's `main` — the graph routes with no draft named
(`/graph/save`, `/graph/nodes/create`, `/graph/edges`, `/graph/commands/batch`) and `POST …/bulk-ingest`
— gets **403** `{type: "access_denied", code: "publish_required", required:
"workspace:datasource:publish"}` (`require_publish_for_main`, `backend/app/api/v1/versioning_gate.py`).
An API key never holds publish: it writes `main` directly, publishes a draft (`POST …/publish`) or merges
a draft's merge request only if its owner (the person, or the service account for an `nxsat_` key) holds
publish (`require_publish`, otherwise 403 `publish_required`). It may sync a graph
(`POST …/graphs/{id}/sync`) on the same terms; the `force` and `allowMassDelete` overrides stay a
workspace admin's. It cannot call the fork-review merge, revert or restore routes at all (403
`api_key_not_allowed`).
`workspace_publisher`, `workspace_data_engineer` and the admins hold publish; `workspace_member` does
not.

### Head-bound approvals

`approve_pr` (`service.py:2329`) records each approval in `merge_requests.approvals` as `{actor:
{headCommitId, headSeq, at}}`: the source draft's head at that moment, and that commit's own seq. It
takes an optional `expectedHeadCommitId` (the head the reviewer loaded) and answers **409**
`head_moved {prId, headCommitId}` when the draft has moved on. Whoever opened the PR gets **403**
`self_review` only where its data source's policy has someone else approve ([People may approve
their own reviews](/guide/versioned-graph-settings#drafts-selfapproval) off); the
draft's owner, when someone else opened it, approves either way. Where the policy has someone else
merge ([People may merge their own reviews](/guide/versioned-graph-settings#drafts-selfmerge) off), whoever
opened it gets **403** `self_merge` on merge, and a direct publish is
**409** `review_required`. A merged or closed PR is 404. The PR row is locked for the
transaction (bounded), so two reviewers approving at once both land.

An approval holds until a content commit lands on the draft after its `headSeq` (`_approvals`,
`service.py:2843`). A pull that rewrote none of the draft's own edits (`stats.rebased` all zero) is not
content and keeps it; an approval with no recorded head (given before the
`20261018_1000_gv_mr_approvals` migration) is stale. The merge gate `_require_approvals` passes a PR with
no requested reviewers; otherwise it answers **409** `{type: "approval_required", pending, stale}`, where
`pending` is every requested reviewer without a standing approval and `stale` those of them whose
approval went stale. It runs before the merge is computed, and for a merge large enough to queue, before
the job is queued. A workspace manager who was not asked may approve; that approval does not count
toward the gate.

### Frozen, trashed and purging graphs

`_assert_writable` refuses a content write to a graph that is not live with **409** `{type:
"graph_not_writable", state, reason, retryable: false}`: `state` is `frozen` (editing paused),
`trashed` (its data source is in the trash) or `purging` (a purge of it exists). Only `live` and
`frozen` are stored (`graphs.lifecycle_state`); the other two are derived from `deleted_at` and the
purge job. It covers opening a draft, saves, staging, checkpoints, pulls, publish, merge, revert,
restore, forking, bulk import, sync and resync, and creating an import or publish job. Reads, exports,
abandon, reviews and member changes are not refused.

A publisher pauses and resumes editing with `POST …/graphs/{gid}/lifecycle/freeze` and `…/unfreeze`
(`{expectedRev}` → `{graphId, state, rev}`; `set_frozen`, `service.py:1814`). A stale `expectedRev` is
**409** `version_conflict`, and asking for the state the graph is already in is a 200 that changes
nothing. A freeze is refused while version control is still being enabled (409 `integrity`).

Draft writers take the graph's lifecycle key (`gvlifecycle:<gid>`) shared before `_assert_writable`;
a freeze, trash, restore or purge being queued takes it exclusive. So a freeze waits for the saves in
flight, and a save that asks after it waits for it and then sees `frozen`. A wait past
`GRAPHVER_GRAPH_LOCK_TIMEOUT_MS` is 503 `lock_busy`. Main writers do not take the key; they hold
`_lock_graph`, which a freeze takes after it.

### Gate order

The first refusal wins.

- **Draft write** (`_apply_ops_once`, `service.py:6751`): 409 `integrity` while version control is
  still being enabled → lifecycle key shared → `_assert_writable` →
  the draft's row lock (404 if it is not this graph's) → an `Idempotency-Key` replay answers here → 409
  `graph_not_writable` → 409 `branch_closed` (`_require_open`) → 403 (`_require_edit`). A save to `main`
  through `/graph/changes` is 409 `main_write_forbidden` before any lock. Stage, checkpoint and pull run
  the same checks with no replay, so their 409 `graph_not_writable` comes before the row lock.
- **Publish** (`service.py:1159-1180`): fold staged edits (a checkpoint) → `_lock_graph` →
  `_assert_writable` → draft row lock → 409 `branch_closed` → 409 `job_active` while an import runs on the
  draft → staged edits that arrived since are folded by a retry → 403 (`_require_publish`: owner of a
  private draft, maintainer of a shared one) → 409 `not_up_to_date` → merge.
- **Merge a draft's merge request** (`service.py:2786-2818`): fold staged edits → `_lock_graph` → PR still
  live → `_assert_writable` → draft row lock → 409 `branch_closed` → 409 `job_active` → 409
  `approval_required` → 409 `not_up_to_date` → merge.

---

## Related chapters

- [02 · Data Model](02-data-model.md) — the tables, append-only + head-pointer discipline, the op model.
- [04 · Projection & Cache](04-projection-and-cache.md) — how a committed `main` becomes FalkorDB reads;
  why publish forces a reseed.
- [05 · Ontology Governance](05-ontology-governance.md) — the commit-boundary gates referenced throughout.
- [06 · API Reference](06-api-reference.md) — the HTTP surface for every operation here.
- [`../VERSIONING_DRAFTS_LINEAGE_AND_MERGE.md`](../VERSIONING_DRAFTS_LINEAGE_AND_MERGE.md) — the merge
  data-loss root-cause memory (context for §3.3).
