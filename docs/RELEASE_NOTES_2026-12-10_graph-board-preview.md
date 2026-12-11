# The new Graph canvas, as a preview, and FalkorDB 4.22.6 — 2026-12-10

The Graph canvas couldn't be shown to the people it was meant for. It didn't respect
containment: a domain's systems were drawn beside the domain, joined by dashed lines, in one flat
layout with the lineage. Its chevron often did nothing, zooming opened and closed entities, and
every expand laid out the whole board again. It also had to work on graphs of millions of
entities, with containers of hundreds of children that each hold hundreds more, and types that
contain themselves to any depth.

This release brings a rebuilt Graph canvas as a preview, off by default, and the fixes the current
Graph canvas needed for everyone. Behind the new canvas, the server keeps a few helpers on each
versioned graph, so the canvas's reads stay fast at 5 million entities. FalkorDB moves to 4.22.6,
whose indexes come back whole after a restart.

> **Operator action:**
>
> - **FalkorDB moves to 4.22.6, and there is no way back to 4.18.** Take a backup first, upgrade
>   replicas before their master, and move the data through the RDB. See [§4](#4-rollout).
> - **No database migrations.**
> - After the upgrade, the versioning worker writes the helpers onto each versioned graph by itself:
>   about 18 minutes and +5.6% memory at 5 million entities. Once they are written, **restart
>   FalkorDB once.**
> - **The new canvas stays off** until an administrator switches it on. The pilot runs on a
>   deployment of its own ([the release criteria](features/graph-board-release.md)).

Companions, each authoritative for what it covers:

* [`guide/GRAPH_BOARD.md`](guide/GRAPH_BOARD.md): the user guide to the new canvas.
* [`features/graph-board-release.md`](features/graph-board-release.md): what was measured, what
  gates a merge, the pilot, graduation and rollback.
* [`FALKORDB_DEPLOYMENT.md`](FALKORDB_DEPLOYMENT.md): *Upgrading to 4.22.6* (§5c), and the stored
  helpers (§7.5).
* [`CONFIGURATION.md`](CONFIGURATION.md): the two new settings, generated from the code.
* [`../CHANGELOG.md`](../CHANGELOG.md): the per-change record.

---

## 1. The new Graph canvas (with the switch on)

**The new Graph canvas** (`graphExplorerEnabled`, under **Administration → Features**) decides
which canvas a Graph view opens on. With it on:

- **It opens on the top level** and opens each entity in place, its children inside it, level by
  level. Zooming changes how much each card says, never what is open or where it sits. A big
  container shows a window and a **+N more** tile; **Focus inside** goes as deep as the data goes.
- **Islands, Flow and Tree**, one switch away, on the same open levels.
- **Lineage and every other relationship at every level**, rolled up to what is drawn, with the
  legend's filters and the board's own Edge density.
- **The structure panel and Types**, **search across the whole graph**, and going to any entity:
  30 levels down, drawn in about 0.3 s.
- **Trace and the Lens** on the board, with the trace dock, its history, links and saved traces.
- **Arrange it and keep it**: each person's board is kept, and an editor can save it as the view's
  default.
- **Edit in a draft**: rename, add, delete, duplicate, move to another parent by the card's grip,
  draw links, change properties in bulk, then Review & Save.
- **Display rules, the display settings and the status banners**, as the Context View has them.
- **The keyboard and screen readers**: one tab stop, the arrows by structure, Shift+F10 for a card's
  menu, focus kept after each action, and a status region that says what changed.
- **Its own fallback** if it breaks: Reload the board, or open the view on the current Graph
  canvas. The error is reported to telemetry.
- **Built for scale**: at most 4,000 cards drawn at once; 100,000 entities loaded in 164 MB.

The [guide](guide/GRAPH_BOARD.md) walks through each, with screenshots.

## 2. What changes for everyone, switch on or off

**The current Graph canvas:**

- **It opens what you click.** The chevron took a press that moved a pixel for a drag of the
  card. A card whose child count the server didn't send now offers its chevron when its type
  holds others.
- **Zooming no longer opens or closes entities.** Level of detail by zoom is off until the
  Technical view's switch turns it on.
- **An expand's children are never stacked at one spot or lost**, and **a saved entity stays
  inside its parent** after a draft save.
- **Links drawn or moved between cards are kept**: they are staged for Review & Save. Before, they
  went onto the canvas and were never saved.

**Every canvas:**

- **Paging the top level, or a layer's entities, reads every entity once.** On FalkorDB 4.18 a page
  could repeat names and leave others out.
- **A child held twice is one child.** Where two containment relationships join the same two
  entities, a container's count and its **+N more** count it once, its pages all load, and the
  entity drawer counts it once. An entity that holds itself is no longer read as its own parent.
- **Search ranges from level 2 pass no entity twice.** Saved searches, views and rules that ask for
  ancestors or descendants from level 2 no longer match through a containment loop.
- **Traces over large lineage build faster**, in the Context View as on the new canvas: on the new
  canvas, a trace of 4,500 entities takes 3.3 s instead of 4.4 s.
- **Reads use the stored helpers where they are ready** (§3.1). They answer as before, faster.
- **Administration → Telemetry** gains **Errors — what broke, and how often**, and its summary API
  gains `clientErrors`. Only the new canvas reports errors so far.
- **FalkorDB 4.22.6 follows a path of several hops by trails:** never the same relationship twice,
  though it may pass an entity again. A Cypher query of your own can return other rows than on
  4.18. Through a containment cycle, an ancestor chain now goes round it once and on to the top.
- **Under a burst of writes to one graph**, 4.22.6 answers "Write queue is full" and stays up. The
  backend answers that as busy (429, retried), as it does a full query queue.

## 3. Engineering

### 3.1 The stored helpers

On a key the platform owns (a versioned graph's projection), every entity carries four reserved
properties: its child count, its parent count, a generation, and its name's words. One stamp node
says whether readers may trust them.

- **Written with the data.** The projector keeps each count in the same statement as the
  relationship it counts, on every write and delete. A count moves only when the first
  relationship between two entities is made or the last one goes, because a child is counted once.
- **Checked.** Every hour, 1,000 random entities of each ready key are recounted. Any difference
  marks the stamp dirty, sends reads live at once, and writes the key whole again.
- **Read.** The top level is the entities whose parent count is 0, an index lookup. Child counts,
  ancestor chains and the Types tab read the helpers. A container with more than 2,048 children
  is paged from a sorted set on the cache Redis.
- **Only where the platform owns the key.** A customer's key never gets them, and its reads stay as
  they were. `GRAPH_HELPERS_READS=0` sends every read live without a deploy.

### 3.2 Why FalkorDB 4.22.6

Before 4.22.3, FalkorDB loses an index's entries of 0, 0.0 and false whenever it builds the index
again from an RDB: a restart, a failover, a replica's full sync (FalkorDB #3512). A lookup through
the index then misses those entities. Reproduced on 4.18.3, it emptied the board's top level after a
restart, and it hits indexes `main` already had: `level`, and aggregated lineage's level and depth
pairs. The backend reads the server's version as it connects, and uses the parent-count index only
on 4.22.3 or later; anywhere else it walks each type's parents, which is right but takes seconds on
a large graph.

### 3.3 Measured

Every target, met, restated or missed, is in [the release criteria](features/graph-board-release.md).
In short, at 5 million entities: the top level's first page answers in 13.7 ms, a page of a
100,000-child container in 13–16 ms, and the Types tab's counts in 2 ms (medians, one reader). At
731,822 entities, before this release, the same reads took 7.6 s, 88–265 ms and 1.7 s. Five
browser targets and four back-end targets are known misses, agreed with the maintainer, each with
its follow-up.

## 4. Rollout

1. **Back up FalkorDB.** It is the only way back from 4.22.6.
2. **Upgrade FalkorDB to 4.22.6** through the RDB, never an AOF incremental. Upgrade each replica,
   fail over to one, then upgrade the old master; in a cluster, shard by shard. Run the check in
   *Upgrading to 4.22.6* first on any graph another tool writes
   ([`FALKORDB_DEPLOYMENT.md`](FALKORDB_DEPLOYMENT.md), §5c).
3. **Deploy the application.** There are no migrations.
4. **Let the helpers be written.** The versioning worker finds each versioned graph without them
   (every `GRAPHVER_HELPERS_SCAN_SECS`, 120 s), and writes one key at a time, pausing so reads come
   first. Until a key is ready, its reads count live, as before.
5. **Restart FalkorDB once** after those first backfills: the board's small reads stay slower until
   FalkorDB loads the key from disk again. At 5 million entities, the restart took 43 s.
6. **For the pilot only:** switch on **The new Graph canvas** on the pilot's own deployment.

## 5. Values

| Setting | Default | What it does |
| --- | --- | --- |
| `GRAPH_HELPERS_READS` | `1` | `0` sends every read live, whatever the stamps say. |
| `GRAPHVER_HELPERS_SCAN_SECS` | `120` | How often the versioning worker looks for graphs whose helpers aren't ready. |

In code: the canvas draws at most 4,000 cards; a container shows at most 200 children before
**Focus inside**; it opens no deeper than 64 levels below its focus; a container's sorted set is kept
an hour; and the board's statements ask for at most 10,000 rows, or the server's cap when that is
lower.

## 6. Verifying it worked

* `INFO modules` on FalkorDB names `ver=42206`.
* Each versioned graph's watermark (`GET /api/v1/{ws_id}/versioning/graphs/{graph_id}/watermark`)
  answers `helpers.ready: true` once its backfill is done.
* `falkordb_roots_read_live_total` stays at zero: the top level is read from its index.
* **Administration → Telemetry** shows **Errors — what broke, and how often**.
* With the switch on, a Graph view opens on its top-level cards. A card's count pill opens it in
  place. `?` lists the keys and links the guide.
* The live tests, as CI's live job runs them, from `backend/` against a FalkorDB 4.22.6 on
  `localhost:6379`: `RUN_FALKOR_LIVE=1 python -m pytest
  tests/integration/test_board_helpers_live.py tests/integration/test_board_stored_counts_live.py
  tests/integration/test_board_roots_reload_live.py -q`.

## 7. Known limitations and follow-ups

* **After going to an entity**, each container above it shows only the way down and a **+N more**
  tile. The entity's lineage to what those tiles hold isn't drawn until **Show more** loads it.
  Follow-up: load the first page of each container opened on the way.
* **A graph whose containment points from child to parent** (`BELONGS_TO`, or any type declared
  that way) is read upside down, by every canvas: the leaves come out at the top. This predates the
  release; `main` has just made writes follow a type's direction, and the reads are the follow-up.
* **A search by words reads every name**, because FalkorDB's full-text index can't answer word
  starts exactly on its own. At 5 million entities that takes 24–31 s, and with several sessions
  the canvas's other reads queue behind such searches. Follow-up: a list of the words that exist.
* **A search can count, and list, an entity twice where containment isn't a tree**: an entity in a
  folder two roots hold, reached from both. Follow-up: keep a search's parts from overlapping.
* **The agreed misses**: press to paint, the longest task, the lines' projection, pan and Fit in the
  browser; a page beside a lineage hub, ancestor chains not yet cached, search by words and eight
  readers on the back end. Each is in the release criteria with its follow-up.
* **Cards can cross while they glide.** Every settled board passes the no-overlap check.
* **The board frames itself once more** when its lineage first lands, unless the reader has moved
  the camera.
* **In a draft, a second containment relationship** between a container and a child it already
  holds adds one to the container's count until the draft is saved.
* **Screen readers** were checked by tests and axe, not by a person. One pass with NVDA or
  VoiceOver is part of the pilot.
* **Not in this release:** a way to explore the graph freely (the Explore mode), a guided start,
  and a mode for presenting. Muted text's contrast, glyphs beside colour-only signals, larger targets
  on zoomed-out cards, a setting to turn off single-key shortcuts, and panning from the keyboard are
  left for a follow-up.
* **Found on `main` too, and unchanged here:** an entity whose name isn't stored as its display
  name can be skipped or repeated by the server's pages; search's read of which types keep raw
  properties scans every entity; and the row-cap counter counts search's full pages as replies at
  the cap.
