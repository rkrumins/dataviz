# Enterprise FalkorDB Architecture & Disaster Recovery Specification

> **At a glance.** The reference architecture and operations spec for {brand}'s FalkorDB
> graph read layer on GKE — for SREs and infra engineers deploying and running it. Covers
> the multi-zonal Redis Cluster topology, auto-healing and failover, the memory / AOF /
> engine-upgrade rules that keep an instance alive, cross-region DR, and the
> topology-aware application client. FalkorDB is a **disposable projection** of Cloud SQL:
> any graph rebuilds from the system of record, which is what makes an aggressive,
> evictable posture safe.

**Document Version:** 1.0
**Target Environment:** Google Kubernetes Engine (GKE)
**Workload:** Multi-Tenant Enterprise Graph Service (Heavy Reads, Spiky Writes)

**Related:** [FalkorDB DR Runbook](/docs/falkordb-dr) (backup/restore procedures) ·
[Self-Host Deployment](/docs/deployment) (single-host Compose path).

---

## 1. Executive Summary

This document outlines the architecture for a highly resilient, multi-tenant FalkorDB deployment on GKE. To accommodate hundreds of distinct tenant graphs with strict high-availability requirements (cost-agnostic), we utilize **Redis Cluster Mode** (no Sentinels) configured with a **9-Pod Bulletproof Zonal Topology**.

This architecture guarantees that even in the event of a complete GCP Availability Zone failure, every graph shard maintains at least one active Master and one active Replica, preventing read-workload cascading failures.

---

## 2. Infrastructure Specification

| Component | Specification | Description |
| :--- | :--- | :--- |
| **Cloud Provider** | GCP (e.g., `us-central1`) | Multi-zonal region required (Zones A, B, C). |
| **Compute Nodes** | `n4-standard-16` | 16 vCPUs, 128GB RAM for high concurrency and memory buffering. |
| **Orchestration** | GKE + Kubernetes Operator | FalkorDB Operator or KubeBlocks for StatefulSet management. |
| **Storage** | Premium SSD Persistent Volumes | Critical for low-latency AOF (Append-Only File) background disk I/O. |

---

## 3. Pod Topology & Distribution (The 9-Pod Rule)

The cluster is divided into 3 Shards. Each Shard owns a subset of the 16,384 hash slots.
To achieve multi-zonal resilience, each Shard is configured with **1 Master** and **2 Replicas**. 

Kubernetes `topologySpreadConstraints` and strict `podAntiAffinity` are used to distribute these 9 pods perfectly across the 3 GCP zones.

### Logical/Physical Layout Map

| GCP Zone | Host Node (Example) | Pod ID | Cluster Role | Shard Assignment |
| :--- | :--- | :--- | :--- | :--- |
| **Zone A** | `gke-node-a-1` | `fdp-0` | **Master** | Shard 1 |
| **Zone A** | `gke-node-a-1` | `fdp-1` | Replica | Shard 2 (Replica B) |
| **Zone A** | `gke-node-a-1` | `fdp-2` | Replica | Shard 3 (Replica C) |
| **Zone B** | `gke-node-b-1` | `fdp-3` | **Master** | Shard 2 |
| **Zone B** | `gke-node-b-1` | `fdp-4` | Replica | Shard 3 (Replica B) |
| **Zone B** | `gke-node-b-1` | `fdp-5` | Replica | Shard 1 (Replica B) |
| **Zone C** | `gke-node-c-1` | `fdp-6` | **Master** | Shard 3 |
| **Zone C** | `gke-node-c-1` | `fdp-7` | Replica | Shard 1 (Replica C) |
| **Zone C** | `gke-node-c-1` | `fdp-8` | Replica | Shard 2 (Replica C) |

The invariant this layout guarantees: **every shard keeps a master and at least one
replica in the surviving zones through any single-zone loss** — no shard ever falls back
to master-only reads.

```mermaid
flowchart TB
    subgraph ZA["Zone A"]
        A0["fdp-0 · Shard 1 MASTER"]
        A1["fdp-1 · Shard 2 replica"]
        A2["fdp-2 · Shard 3 replica"]
    end
    subgraph ZB["Zone B"]
        B0["fdp-3 · Shard 2 MASTER"]
        B1["fdp-4 · Shard 3 replica"]
        B2["fdp-5 · Shard 1 replica"]
    end
    subgraph ZC["Zone C"]
        C0["fdp-6 · Shard 3 MASTER"]
        C1["fdp-7 · Shard 1 replica"]
        C2["fdp-8 · Shard 2 replica"]
    end
    A0 -. replica .-> B2
    A0 -. replica .-> C1
    B0 -. replica .-> A1
    B0 -. replica .-> C2
    C0 -. replica .-> A2
    C0 -. replica .-> B1
```

---

## 4. Routing & Data Distribution

Because this is a multi-tenant environment, entire tenant graphs are distributed across the cluster.

1. **Deterministic Placement:** An application creates a graph (e.g., `tenant_A_data`).
2. **Client Routing:** The cluster-aware application client hashes the graph name to a specific hash slot (e.g., falling in Shard 2).
3. **Zero-Hop Writes:** The client routes write commands directly to the Master of Shard 2 (Zone B).
4. **Read Scaling:** Analytical read queries (`GRAPH.RO_QUERY`) are automatically load-balanced by the client to the Replicas in Zone A and Zone C.

---

## 5. Auto-Healing & Recovery Scenarios

### 5.1 Single Node Hardware Failure (e.g., Zone B Node Crashes)

**Impact:** Loss of `fdp-3` (Master, Shard 2), `fdp-4` (Replica), and `fdp-5` (Replica).

1. **Quorum:** 6 pods remain. The remaining Masters retain quorum.
2. **Detection:** Gossip protocol marks `fdp-3` as dead.
3. **Failover:** Shard 2's remaining replicas (`fdp-1` in Zone A, `fdp-8` in Zone C) hold an election. The cluster promotes `fdp-8` to Master.
4. **Traffic Update:** Clients attempting to hit `fdp-3` receive a `MOVED` redirect and update their routing tables to hit `fdp-8`.
5. **Restoration:** GKE automatically reschedules missing pods to a healthy node in Zone B, reattaches PVs, and instances perform a differential sync.

*No data loss. What the application sees is a HOLD, not a transparent
switch:* the cluster does not begin an election until `cluster-node-timeout`
(15s) has passed, so for those seconds the shard's keys have no master. Reads
fail fast with a 3-second retry hint and the canvas keeps serving its last
answer behind a "Reconnecting to the graph store" line; a running rebuild
waits for the node and resumes from its checkpoint. The circuit breaker is
NOT allowed to open for this — a failover is a pause, and treating it as an
outage is what used to answer every user with "Circuit open" for 30s at a
time, long after the promotion had finished.

### 5.2 Full Zonal Outage (e.g., Zone C Datacenter Drops)

**Impact:** Loss of `fdp-6` (Master, Shard 3), `fdp-7` (Replica), and `fdp-8` (Replica).

1. **Quorum:** Zones A and B survive. Masters 1 and 2 retain quorum. 
2. **Detection & Failover:** Shard 3's Master is dead. Its surviving replicas are in Zone A and Zone B. One is promoted to Master.
3. **Cluster State:** After failover, **every single Shard (1, 2, and 3) still has exactly 1 Master and 1 Replica active in the surviving zones.**
4. **Read Preservation:** Because replicas still exist for every shard, read-only queries keep being spread across them and do not all fall back onto the Masters. (Read-only Cypher is offered to a replica that is in step with its master, within a lag threshold, and never inside the window after this process's own write to that graph — see `AGGREGATION_PIPELINE.md`. A provider can be pinned to master-only reads.)

*Downtime: < 1 second for Shard 3 writes. Slight read latency increase as capacity drops from 6 replicas to 3 across the cluster.*

---

## 5aa. Replication Under Heavy Writes (read this before a large rebuild)

This is the mechanism behind the worst failure this deployment has had: a
rebuild of a densely connected graph taking a whole shard down.

**FalkorDB replicates a write query by RE-RUNNING it.** Below
`EFFECTS_THRESHOLD` (µs per modification, default **300**), the master ships
the Cypher itself and every replica executes the whole query again. A rollup
apply batch is hundreds of cheap MERGEs, so it is always under the threshold
and always replicated this way. Two properties make that dangerous:

- a replicated command runs on the replica's **main thread**, not a worker;
- it runs **without a timeout** — the server-side `TIMEOUT` is deliberately
  not applied to replicated commands.

So a replica re-running a batch over a dense graph answers no `PING`, no
cluster-bus gossip and no reads for as long as the batch takes. With a 3s
probe timeout and 3 failures, ~30 seconds of that is enough for the kubelet
to restart it, the cluster to mark it FAIL, and the run to die on a refused
connection to its shard.

**Set `EFFECTS_THRESHOLD 0`** (in `FALKORDB_ARGS`, and on every node —
masters decide how they replicate, and a promoted replica must already carry
it). At `0`, every effects-capable write replicates as a compact change log
the replica applies directly, which is orders of magnitude cheaper than
re-running the query. Admin → Graph store flags any master that has replicas
and a threshold above 0, and can set it at runtime.

Three settings back that up:

| Setting | Shipped | Why |
| --- | --- | --- |
| `--repl-backlog-size 1gb` | was 256mb | The window a disconnected replica can catch up through without a full resync. A rebuild fills 256 MB in seconds. |
| `--client-output-buffer-limit replica 2gb 1gb 300` | was the 256 MB default | When a replica's output buffer overflows, the master **drops it** and it comes back with a full resync — a fork and a whole-dataset transfer, under the same write load that caused it. |
| `--repl-timeout 300` | was 60 | A full resync of a large shard takes longer than a minute; timing it out mid-transfer starts it over. |
| `--cluster-node-timeout 15000` | was 5000 | How long a node may be silent before the cluster calls it failed and elects a replacement. A node busy applying replication is silent for seconds at a time, and a 5s window turned that into an election — a promotion no one needed, and a slot map churn every client had to follow. The cost of 15s is that a genuinely dead master is replaced three times slower; the application covers that window (reads fail fast with a retry hint and keep serving cached data, a rebuild waits and resumes), so the trade is worth it. |

And the liveness probe gets room to be slow: `timeoutSeconds: 10`,
`failureThreshold: 6`. A busy main thread is not a dead process, and the
readiness probe (strict, 3s) already takes a busy node out of rotation.

Finally, the application does not rely on any of this alone: a rebuild asks
the master how many replicas have acknowledged its writes (`WAIT`) and holds
when they fall behind, so it can never write faster than its replicas absorb.
See `AGGREGATION_PIPELINE.md`.

### `NOREPLICAS`: when the master refuses writes on its own

`min-replicas-to-write` (with `min-replicas-max-lag`) makes a master refuse
**every write** — `-NOREPLICAS Not enough good replicas to write` — while it
has too few replicas in sync. Reads are unaffected throughout; the guard is
only ever about writes.

**The manifests in `deploy/` do not set it.** If you are seeing `NOREPLICAS`,
something else did: a managed FalkorDB offering that sets it by default, a
Helm values override, or a hand-edited conf. It is a reasonable hardening —
just know what it costs, because a replica replaying an RDB *is* a replica
that is out of sync, for as long as the replay takes. On the node sizes in §2
that is up to an hour, and for that hour the shard's master takes no writes.

What the application does about it (`_is_no_replicas_error`,
`falkordb_provider.py`):

| | |
|---|---|
| Circuit breaker | **Ignores it.** It is a logical `ProviderBusy`, like `ProviderLoading`. Before this it was an unclassified `ResponseError`: three refused writes opened the breaker, and a condition that blocked only writes started refusing every **read** of that graph too. |
| Rebuilds | Park and resume — `AGGREGATION_MAX_QUIESCE_EVENTS` (20) waits of `FALKORDB_NOREPLICAS_RETRY_AFTER_S` (180 s) = **one hour**, none of them spending a retry. Raise either and the pair must still cover your reload time; `test_falkordb_no_replicas.py` fails if the product drops below an hour. |
| Interactive writes | HTTP **429 + Retry-After**, naming the node and saying reads are unaffected — not a 500, and not "the store is down". |
| Reads | Sent as `GRAPH.RO_QUERY`, which the guard does not touch. `-NOREPLICAS` is a **per-command** refusal and `GRAPH.QUERY` is write-flagged whatever the Cypher inside it says, so a projection probe, a reconcile count and a `/graph/neighbors` lookup — all pure `MATCH … RETURN` — used to be refused alongside the writes, and the raw error text reached operators. Same node either way: no `GRAPH.*` command is in redis-py's read table, so nothing is routed to a replica by this. |

The rebuild does **not** treat it as the store being unreachable, deliberately:
the node is answering, and holding the graph lease for an hour under a
diagnosis of "not answering" would be both wrong and blocking. Parking
releases the lease and the write slot for the window in which nothing can
write anyway.

If an hour is not enough for your node sizes, raise
`FALKORDB_NOREPLICAS_RETRY_AFTER_S` rather than the park count — the parks are
also spent on genuine write-latency quiesce, and they are per job.

#### If you do set it, set it to 1

On a shard of one master and N replicas, `min-replicas-to-write 1` buys the
durability that actually matters — a write cannot be lost to a master failure
without at least one replica already holding it — and `2` buys only survival of
a simultaneous master + replica loss. That second failure is rarer, in this
topology, than the maintenance the setting breaks: with 2 replicas per shard,
requiring 2 in-sync acknowledgements means **any single replica rotation stops
every write on that shard** for as long as the replacement takes to load its
dataset, which §2's node sizes put at up to an hour. A node drain becomes a
shard-wide write outage; a rolling upgrade becomes three of them.

The same reasoning is why the application's own replica gate waits for
`AGGREGATION_REPLICA_ACK_MIN` = **1** by default and degrades to however many
replicas are actually attached (`min(want, attached)`) rather than holding for
a replica that is not there — see `AGGREGATION_PIPELINE.md`, "A replica that is
gone". Raising the two together is the configuration that turns one drained
node into a stalled fleet.

---

## 5a. Memory Sizing Rule (read this before raising maxmemory)

> **Warning:** Setting `maxmemory` **above** the host/VM capacity converts graceful
> `OOM command not allowed` write errors into host-level OOM **kills** of the whole
> instance — each restart then pays a multi-minute AOF replay. `maxmemory` is a ceiling,
> not a reservation. Grow the host first, then `maxmemory`.

`maxmemory` must fit INSIDE the machine that runs the container, with
headroom — it is a Redis-level ceiling, not a reservation, and setting
it above the host/VM capacity converts graceful `OOM command not
allowed` write errors into host-level OOM kills of the whole instance
(observed live 2026-07-11: `maxmemory 12gb` on a 12GB Docker Desktop VM
shared with 8 other containers — the instance died repeatedly under
load and each restart paid a multi-minute AOF replay, presenting as
"the stack blew up and is not recovering for hours").

> **There is ONE sizing rule, and it is the formula in
> [*Sizing: the ceilings share ONE budget*](#sizing-the-ceilings-share-one-budget)
> below.** `maxmemory` is only one of its terms; query memory and the
> replication buffers are charged inside the same container limit. Do not size
> on a flat share of the machine — that is how a pairing that looks
> conservative (62% of the node) ends up needing 119% of the container.

The rest of this section is the reasoning behind the first term, and the
recovery cost that belongs in the same decision:

- the dataset should sit around **60% of `maxmemory`** in steady state —
  BGSAVE/BGREWRITEAOF fork copy-on-write spikes usage well above the resident
  dataset while writes are in flight, which is where the formula's `1.25 ×`
  comes from;
- if the dataset legitimately needs more, grow the CONTAINER first (on a
  laptop: Docker Desktop → Settings → Resources → Memory), re-run the formula,
  then raise `maxmemory`;
- lowering `maxmemory` on a LIVE instance below its current usage denies every
  write immediately under `noeviction`. Check what each node holds first —
  Admin → Graph store shows used and `maxmemory` per node.

Recovery time is part of sizing: an AOF *incremental* replays
command-by-command (minutes per GB) while the *base* RDB bulk-loads
fast — keep the incremental small (see the auto-rewrite thresholds in
the compose files) or restarts of a large instance take tens of
minutes, during which liveness MUST NOT kill the process (see below).

## 5b. Local Durability: AOF Is Mandatory

> **Important:** Snapshot-only persistence is **not** sufficient — a restart reloads the
> last RDB and silently drops every write since it. Every shipped topology must run with
> AOF on (`--appendonly yes --appendfsync everysec --aof-load-truncated yes`), which
> bounds the loss window to ~1 second and tolerates a torn AOF tail after a crash.

Every shipped topology (compose files, k8s manifests) runs FalkorDB with
`--appendonly yes --appendfsync everysec --aof-load-truncated yes`.

Snapshot-only persistence is NOT sufficient: a restart reloads the last
RDB and silently drops every write since it. Observed live (2026-07-11):
a stack restart minutes after a graph import resurrected the graph with
its containment edges but WITHOUT its lineage edges (the RDB save fired
mid-import), after which every aggregation run correctly produced zero
cells — presenting as "aggregation is broken" when the data layer had
lost the input. AOF `everysec` bounds the loss window to ~1 second;
`aof-load-truncated` tolerates a torn AOF tail after a crash instead of
refusing to start. Keep RDB snapshots enabled alongside AOF — they
remain the fast-restart and DR-export mechanism.

## 5bb. Forks, and the settings a rebuild cannot hold its way out of

A rebuild took a master and its replica down. Read §5aa for the write side;
this section is the four settings that decided how expensive each step was.

**A fork under write load costs the dataset twice.** `BGSAVE`, an AOF rewrite
and a replica's full resync all fork, and every page the parent writes while the
child lives is copied. A rebuild writing at full speed dirties most of them, so
the node's memory approaches `2 × RSS` and meets the container limit. The
pipeline now **holds its writes for the whole fork** (`AGGREGATION_HOLD_MAX_SECS`;
see `AGGREGATION_PIPELINE.md`), which makes a fork survivable. It does not make
one free, and it cannot hold through a fork the node takes on its own schedule.

* **`--save 21600 1`, not `--save 3600 1`.** The RDB here is a *floor*, not the
  recovery path: AOF is, and an RDB is read only when the appendonlydir is
  missing or quarantined, or across an engine upgrade (§5c). Its value does not
  decay in six hours — Cloud SQL is the source of truth for every graph (§6) —
  while an hourly save forked the node every hour whatever else it was doing.
* **`--auto-aof-rewrite-min-size 512mb`.** The default 64 MB rewrites a small
  AOF repeatedly for nothing. The *percentage* is deliberately left at its
  default: lowering it shortens restart time by bounding the incremental tail,
  but only in proportion — on a 13 GB base even 80% leaves 10 GB to replay —
  and it buys that by forking more often, which is the wrong direction. If
  restart time is the binding constraint, shrink the dataset per shard, not the
  rewrite threshold.
* **`--replica-lazy-flush yes` and `--lazyfree-lazy-server-del yes`.** A replica
  following a promotion or a full resync flushes what it held first.
  Synchronously, on 13 GB, that is minutes of a main thread answering nothing —
  which is how a replica that was merely catching up failed its health probe and
  was restarted, turning one node's trouble into two. Freed in the background it
  answers throughout.

The liveness probe already accepts `LOADING`, so a node replaying its AOF is not
killed for taking an hour; readiness stays strict, so it takes no traffic while
it does. `backend/tests/test_graph_store_fork_settings.py` parses the manifests
and fails if any of this drifts, including across the three duplicated shard
blocks in the production-cluster overlay.

## 5c. Engine Version Upgrades: Reload From RDB, Not AOF

> **Caution:** Never carry an AOF incremental across an engine-version bump. Replaying an
> incremental written by the previous engine can SIGSEGV *during the startup AOF load* —
> and with `restart: unless-stopped` that becomes a permanent crash loop that the
> healthcheck may still report as "(healthy)". Migrate persistence through the **RDB
> base** (portable across versions) using the procedure below.

**The AOF *incremental* is NOT portable across FalkorDB engine versions; the
RDB *base* is.** FalkorDB persists graph mutations to the AOF incremental as a
binary `GRAPH.EFFECT` opcode stream that is specific to the engine build. After
bumping the `falkordb/falkordb:vX` image tag, replaying an incremental written
by the PREVIOUS engine can NULL-deref (`AttributeSet_Update` → SIGSEGV) *during
the startup AOF load*, before the server accepts a single query. With
`restart: unless-stopped` this becomes a permanent crash loop, and because the
healthcheck treats the `-LOADING` reply as healthy, `docker ps` can even show
"(healthy)" while it loops. `--aof-load-truncated` does NOT help — it only
forgives a torn tail, not a well-formed-but-incompatible effect. (Observed live
2026-07-12 upgrading v4.16.0 → v4.18.11.)

The RDB base decodes cleanly across versions, so migrate persistence through
RDB whenever the engine tag changes on a topology that persists a volume:

1. **Before** bumping the image tag, on the OLD running engine, compact and
   confirm the write is durable:
   ```
   redis-cli BGREWRITEAOF
   redis-cli INFO persistence | grep aof_last_bgrewrite_status   # want :ok
   ```
2. Boot the NEW image once with **AOF off** so it loads the portable RDB
   (the AOF base RDB, or a standalone `dump.rdb`), then re-enable AOF to mint a
   fresh, engine-native AOF (empty incremental + a base written by the new
   engine):
   ```
   # temporary container / args: drop `--appendonly yes`, add `--appendonly no`
   redis-cli CONFIG SET appendonly yes
   redis-cli INFO persistence | grep -E 'aof_enabled|aof_rewrite_in_progress|aof_last_bgrewrite_status'
   # wait for aof_enabled:1, aof_rewrite_in_progress:0, aof_last_bgrewrite_status:ok, then clean-stop
   ```
   > Gotcha: with `--appendonly yes` and NO `appendonlydir` present, Redis starts
   > **EMPTY** — it does not fall back to `dump.rdb`. Load the RDB with
   > `--appendonly no`, or keep a valid base RDB + a base-only manifest.
3. Validate the RDB before trusting it: `redis-check-rdb <file>` (envelope/CRC
   pre-filter; the definitive check is a boot that loads the graph module).

In **dev**, the `scripts/falkordb-dev-entrypoint.sh` guard performs this
recovery automatically: it detects a startup crash loop and quarantines the
incompatible incremental (moving it to `appendonlydir.poison-*`, never deleting)
so the next boot loads clean from the base RDB. In **prod**, this is a manual
runbook by design — quarantining data should be a human decision made against a
known-good backup, and a crash loop should surface as CrashLoopBackOff and page
an operator, not silently discard writes.

### Upgrading to 4.22.6 (from 4.18 or 4.20): one way

Every image this repository runs is FalkorDB **v4.22.6**, and
`backend/tests/test_falkordb_pins.py` holds them to that one version.

**Why.** Before 4.22.3, FalkorDB loses an index's entries of `0`, `0.0` and
`false` whenever it builds the index again from an RDB: a restart, a failover,
a replica's full sync, a `DUMP`/`RESTORE`, a `GRAPH.COPY` (FalkorDB #3512). The
properties stay whole, but a lookup through the index misses those entities
until each is written again. Every index the platform keeps that holds zeros
is hit: the board's stored parent count (its top level is the entities whose
count is 0), `level`, and aggregated lineage's level and depth pairs. The
backend reads the master's version as it connects (`INFO modules`, and again
from the new master after a failover) and looks the board's top level up in
its index only on 4.22.3 or later. Anywhere else it walks each entity's
parents, which is right but takes seconds on a large graph; each such read is
counted (`falkordb_roots_read_live_total`) and logged with the version found.
The 6.x line (Docker's `latest`) still loses the zeros, so Dependabot is held
below 5.

**What else changes.**
- Under a burst of writes to one graph, 4.22.6 refuses each write past about
  1,024 queued with `Write queue is full` and stays up. The backend sheds that
  reply as busy (429 with `Retry-After`), as it does `Max pending queries
  exceeded`. falkordblite's 4.18.3, whose module carries the same message,
  crashed under the same burst (3,000 concurrent writes to one graph).
- A query's `TIMEOUT` now counts from when it holds the graph's lock, not from
  when it was queued (4.22.4): a read waiting behind a long write is no longer
  killed for the wait. The backend's own deadline still bounds every request.
- A path of several hops (`-[*2..5]->`) follows trails (4.20): never the same
  relationship twice, though it may pass an entity again. On 4.18 the answer
  depended on how the query was written, so a Cypher query of your own (the
  native query panel, a script) can return other rows. The platform's searches
  answer as before, except that through a containment cycle a search for what
  lies two or more levels down (or up) can find one more entity.
- It needs Redis 8.0 or later, which the image ships. `BOLT_PORT` is gone
  (nothing here sets it).

**The way up.**
1. **There is no way back.** 4.22.6 loads an RDB written by 4.18 or 4.20, but
   4.18 can't load one written by 4.22.6: it stops at start with *"The RDB file
   contains module data for the module 'graph' that is not terminated by the
   proper module value EOF marker"*. Take a backup first; it is the only way
   back.
2. Move the data through the RDB, never an AOF incremental, as above.
3. **Replicas first.** A 4.18 replica that full-syncs from a 4.22.6 master gets
   an RDB it can't load. Upgrade each replica, fail over to one, then upgrade
   the old master. In a cluster, do it shard by shard.
4. The first start of 4.22.6 builds every index from the data, so the zero
   entries an older engine lost come back without a write. This was checked by
   loading an RDB written by 4.18.3, and by loading the quickstart image's
   `dump.rdb` on both engines: the same graphs, counts and indexes.
5. A dev volume that 4.22.6 has written stays 4.22.6. To go back, start from an
   empty volume or a backup.
6. FalkorDB #3529, open upstream: loading an RDB can hang when two entities
   share 1,000 or more parallel relationships of one indexed type. The
   platform's only indexed relationship type, aggregated lineage, holds one
   relationship per pair of entities. On a key another writer loads, check
   each indexed relationship type before upgrading (nothing should come back):
   ```
   CALL db.indexes() YIELD label, entitytype WHERE entitytype = 'RELATIONSHIP' RETURN label
   MATCH (a)-[r:<type>]->(b) WITH a, b, count(r) AS n WHERE n >= 1000 RETURN a, b, n LIMIT 10
   ```
   A key with 1,500 parallel indexed relationships between two entities did
   not reproduce the hang here.

## 6. Disaster Recovery (Cross-Region)

In the event of a total GCP Region loss (e.g., `us-central1` goes completely offline), standard HA mechanisms fail. The following DR strategy must be implemented proactively:

1. **Automated Snapshots:** Configure FalkorDB to generate RDB snapshots every 4-6 hours.
2. **Multi-Region Bucket:** Export snapshots automatically to a GCP Cloud Storage Bucket configured with **Multi-Region Replication** (e.g., replicating to `europe-west1`).
3. **Cold Standby / Active-Passive:** Maintain a scaled-down GKE cluster in the secondary region. 
4. **Recovery Protocol:** In a disaster, scale up the secondary GKE cluster, deploy the FalkorDB operator, and initialize the cluster using the latest RDB file from the replicated storage bucket.
5. **DNS Cutover:** Update Multi-Cluster Ingress (MCI) or global load balancer to route application traffic to the secondary region.

---

## 7. Application Client Configuration

The application's FalkorDB provider is topology-aware and selects how to
connect from configuration — **standalone**, **Sentinel**, or **Cluster**.
Because a single FalkorDB graph key lives entirely on one node, Cluster
mode does not split a single graph; it routes the client to the node that
**owns** the graph key (§4) and provides HA + spreads *different* graphs
across shards.

### Topology support matrix (verified live)

Every service — viz-service, **aggregation-worker**, **versioning projection
worker**, insights, control plane — reaches FalkorDB through the *same*
topology-aware factory (`build_graph_client` / the graph-client cache), so
none of them carries topology logic of its own. Verified against a live
3-master cluster (v4.18.11) and a live Sentinel quorum (1 master + 1 replica +
3 sentinels, quorum 2). On v4.22.6, `test_topologies.py` passes on the same
two shapes and on a standalone server with and without a password, and again
after the Sentinel master is killed and its replica promoted:

| Operation | Standalone | Cluster | Sentinel |
|---|---|---|---|
| Connect + `ensure_indices` / `ensure_projections` | ✅ | ✅ | ✅ |
| `GRAPH.QUERY` write / `GRAPH.RO_QUERY` read | ✅ | ✅ (routed to the owning shard) | ✅ |
| Dedicated `{graph}_proj` (aggregation projection) | ✅ | ✅ (own client; may land on a *different* shard) | ✅ |
| **Aggregation worker** `materialize_aggregated_edges_batch` | ✅ | ✅ | ✅ |
| **Versioning projection** factory MERGE + read-back | ✅ | ✅ | ✅ |
| `get_schema_stats` (insights / health) | ✅ | ✅ | ✅ |
| `GRAPH.LIST` (keyless) | ✅ | ✅ **union over all primaries** — a single node sees only its own shard | ✅ |
| `drop_graph` / eviction / orphan purge (`GRAPH.DELETE`) | ✅ | ✅ (verified on all 3 shards) | ✅ |
| Hard master crash → promotion | n/a | n/a | ✅ **writes self-heal, no data loss** |

**Cross-slot hazards: none.** An exhaustive audit of every command we issue on
the graph connection found **zero** pipelines, `MULTI`/`EXEC`, Lua/`EVAL`,
multi-key commands, `GRAPH.COPY`, `GRAPH.BULK` or graph renames. Every graph
command is either keyed to a single graph (so it routes by slot) or a keyless
admin command that fans out explicitly. `_bulk_write_batch` is a
LOADING-aware retry wrapper around ordinary single-key `GRAPH.QUERY`, not a
bulk loader.

**Sentinel failover behaviour (measured).** With writes in flight, `SHUTDOWN
NOSAVE` on the master produced: `ConnectionError` → reconnect+retry 1/3, then
`TimeoutError` retries 2/3 and 3/3, worst single write **6.2s** (inside its 15s
budget) — and **zero errors escaped to the caller**. Sentinel promoted the
replica, the client followed it, and pre-failover data survived replication.
The redis-py Sentinel pool re-runs `discover_master` on every reconnect, so a
promoted replica is picked up without rebuilding the client.

**Ops scripts are NOT topology-aware — by design.** The seed / import /
maintenance scripts speak plain standalone Redis. Against a Cluster they would
reach only one node's slots, and against Sentinel they can land on a demoted
replica — so a wipe or `GRAPH.DELETE` would half-apply and a reindex would
silently skip shards. They all call `assert_standalone_env()` and **refuse to
run** outside standalone. Drive the change through the application (which is
topology-aware) or point them at a standalone instance.

### 7.1 Where config lives

Two layers, most-specific wins:

1. **Per-provider** — the provider record's
   `extra_config.falkordbConnection` (preferred when different providers
   use different topologies; flows through the existing provider API and
   into `FalkorDBProvider(connection_config=...)`):

   ```jsonc
   "falkordbConnection": {
     "mode": "standalone | sentinel | cluster",
     "sentinel": { "masterName": "mymaster", "nodes": [["s1", 26379], ["s2", 26379]] },
     "cluster":  { "startupNodes": [["n1", 6379], ["n2", 6379], ["n3", 6379]] }
   }
   ```

2. **Process-wide env fallback** (when the JSON is absent):
   `FALKORDB_MODE`, `FALKORDB_SENTINEL_MASTER`, `FALKORDB_SENTINEL_NODES`,
   `FALKORDB_CLUSTER_NODES` (the `*_NODES` vars accept `host:port,host:port`).

Default/absent mode = `standalone` — identical to the legacy single-host
path, so existing deployments are unaffected.

### 7.2 Behavior per mode

| Mode | Graph client | Failover |
|------|--------------|----------|
| standalone | direct pool to `FALKORDB_HOST:PORT` | breaker + worker resume |
| sentinel | rides the Sentinel master pool (auto-reresolves the promoted master) | transparent |
| cluster | routes to the node owning the graph key; on `MOVED`/connection drop the client is rebuilt against the new owner and the op retried once | transparent (`_run_guarded`) |

A *sustained* routing/connection failure trips the per-provider circuit
breaker (cluster/sentinel error classes are recognized); a single
transient `MOVED` is retried below the breaker and never surfaces.

### 7.3 Cache Redis in Cluster mode

The provider's ancestor/idempotency cache is a **separate role**
(`RedisRole.CACHE`, configured via `REDIS_CACHE_*` / legacy
`CACHE_REDIS_URL` — see
[DATA_ARCHITECTURE.md → Redis Topology & Decoupling](DATA_ARCHITECTURE.md#redis-topology--decoupling)
and [ADR-022](DECISIONS.md#adr-022-central-role-keyed-redis-config-cachestreams-independent)),
with its own host, auth, and TLS/mTLS PKI, completely independent of the
FalkorDB graph connection described above (§7.1–7.2). It uses cross-slot SCAN
and multi-key pipelines, which a single Cluster node cannot serve, so **Redis
Cluster is unsupported for the cache role** — `resolve_redis_config` rejects
it (`RedisConfigurationError`) for the same reasons Cluster is rejected for
the coordination bus: cross-slot `SCAN`/`DEL`, the bus's cross-slot `XADD`
pipelining, and a non-zero DB index (Cluster only supports DB 0). Point
`REDIS_CACHE_*` at a standalone or Sentinel dedicated Redis instead; without a
configured cache the provider runs cache-disabled (correct, slower) and logs
a loud warning. Note that the legacy URL forms (`REDIS_URL` /
`CACHE_REDIS_URL`) can only express a **standalone** endpoint — a URL
pointing at a Sentinel daemon is dialed directly as if it were the data
node; Sentinel topologies must use the structured vars
(`*_MODE=sentinel` + `*_SENTINEL_MASTER`/`*_SENTINEL_NODES`).
**Redis Cluster remains fully supported for FalkorDB itself**
— this restriction applies only to the cache role. In `dedicated` projection
mode on a FalkorDB cluster, `{graph}_proj` may live on a different shard than
`{graph}` and is routed through its own owning-node client automatically.

### 7.4 Aggregation at scale

The single resumable EXTRACT → COMPUTE → RECONCILE → APPLY pipeline is
always on (the legacy bulk/streaming strategies and their
`AGGREGATION_*_REBUILD_ENABLED` flags were removed; rollback is a version
rollback). Sizing, tuning knobs and provider-protection parameters live in
`docs/AGGREGATION_PIPELINE.md`.

### 7.5 The Graph board's stored helpers

On a key the platform owns (a versioned graph's projection), every node carries four reserved
properties: its child count, its parent count, a generation, and its name's words. The key also
holds one stamp node. These let the board's reads answer without walking the graph: the top level,
child counts, ancestor chains, and a big container's pages. What each property holds is in
[DATA_ARCHITECTURE.md → Stored helpers](DATA_ARCHITECTURE.md#stored-helpers-keys-the-platform-owns).
A customer's key never gets them, and its reads stay as they were.

- **Engine.** The top level is found in a range index on the parent count (`gxPc = 0`). FalkorDB
  before 4.22.3 loses that index's zero entries whenever it rebuilds the index from an RDB: on a
  restart, a failover, or a replica's full sync (FalkorDB #3512). The top level would then come
  back empty.
  - The provider reads the graph module's version from `INFO modules` when it connects, and again
    after a failover.
  - It uses the index only on versions from 4.22.3 up to, but not including, 6.x
    (`falkordb_engine.KEEPS_INDEX_ZEROS`), and only on the master.
  - On any other version it walks each type for its roots. That is correct but slower: seconds on
    a big key. It is counted in `falkordb_roots_read_live_total`.
  - The platform pins 4.22.6 (§5c). In the 5M-entity benchmark, a restart loaded the key in 43 s,
    and each type's roots read from the index equalled a live count.
- **Memory.** In the 5M-entity benchmark on FalkorDB 4.22.6, the helpers added about 260–290 MB
  to the 5,169 MB the graph used without them (5–6%), each type's full-text index on the words
  included.
- **Backfill.** The versioning worker writes the helpers whole on any owned key that has no current
  stamp. It checks every `GRAPHVER_HELPERS_SCAN_SECS` (120 s) and works one key at a time, a window
  of nodes at a time, pausing so reads come first.
  - At 5M entities this took about 18 minutes (1,063 s) on the benchmark's single server.
  - To run it by hand: `python -m backend.scripts.backfill_board_helpers --graph-id <id>`.
  - Until a key is ready, its reads count live.
  - **Restart once after the first backfill.** On a key written before the helpers, the first
    backfill adds four properties to every entity. The board's reads then stay slower until
    FalkorDB next loads the key from disk. At 5M entities, the top level's first page took 13.7 ms
    instead of 8.4, and a 100,000-child container's page at a cursor 16.2 ms instead of 11.5. So
    once the upgrade's backfills finish, plan one restart of FalkorDB. At 5M it loaded the key in
    43 s.
- **Drift.** Once an hour, each ready key is checked: 1,000 random nodes are recounted, and no
  node may be missing its counts. A difference means something wrote the key behind the projector's
  back, such as a script. On any difference:
  - the stamp is marked dirty, so reads go live at once;
  - the drift is counted in `graphver_helpers_drift_total`;
  - the key is written whole again.
- **Switch.** Setting `GRAPH_HELPERS_READS=0` on the API and restarting it sends every read live,
  without a deploy.
- **Full-text index.** Each type gets a full-text index on the words, made but not read yet. A word
  start in FalkorDB's index reaches only the first 94 words that begin with it, and words of
  deleted names hold those places for a while. So a search by words reads the names themselves
  (`docs/search-engine/S0_FINDINGS.md`, §18).
- **Row cap.** FalkorDB drops the rows of a reply past its `RESULTSET_SIZE` without saying so.
  Board statements ask for at most 10,000 rows, or for the server's cap when that is lower (read
  at connect). A reply exactly at the cap is counted in `falkordb_replies_at_row_cap_total` (by
  `op`) and logged once per `op` every 10 minutes. Version control itself needs `RESULTSET_SIZE -1`
  ([NATIVE_QUERIES.md](NATIVE_QUERIES.md)).
- **Big containers.** A container with more than 2,048 children is paged from a sorted set on the
  cache Redis (§7.3), built in the background and kept for an hour. Without a cache Redis, FalkorDB
  answers every page, as before.
- **Known limits at 5M.** In the 5M-entity benchmark, three of the board's reads miss their
  targets. They are listed under `missed` in `backend/scripts/board_budgets.json`, each left for a
  follow-up (p50 / p95, one reader):
  - **A page beside a busy table.** A page of a 300-child container that holds a table 20,818
    lineage relationships point at took 14 / 123 ms, against 8 / 20. One statement walks all of
    that table's incoming lineage to find the page's lineage among its siblings. Follow-up: walk
    each sibling's outgoing relationships instead.
  - **Ancestor chains not yet cached.** Chains for 1,000 entities took 89 / 101 ms, against
    30 / 90, nearly all of it FalkorDB walking up. The board caches chains for 7 days. Follow-up:
    trim the walk.
  - **A search by words.** Its first page took 2.7 s, counting all its matches 31 s, and a search
    inside a folder 24 s. With 4–8 board sessions, each search holds one of FalkorDB's query
    threads that long, so the board's other reads queue behind it. Follow-up: the word list, so
    that the full-text index answers a word start exactly.

---

## Sizing & protection parameters

> These are the graph store's own ceilings. The ceilings ABOVE it — the DB pool, the
> per-source admission gate, the provider semaphore — and the rule that orders every
> deadline in the chain are in
> [`CONCURRENCY_TUNING.md`](CONCURRENCY_TUNING.md). `THREAD_COUNT` is the binding
> constraint on read capacity for the whole platform, so read both before changing it.

How the deployed `FALKORDB_ARGS` values are derived:

- **`THREAD_COUNT`** = ceil(pod CPU limit). **`OMP_THREAD_COUNT` = 1** — per-query
  OpenMP fan-out must not exceed the CPU limit; left unbounded, OMP sizes itself to
  the *node's* cores, and on a big node that causes CFS throttling and CPU spikes.
- **`TIMEOUT_MAX`** must be set for FalkorDB to honor per-query timeouts on WRITE
  queries (`TIMEOUT_DEFAULT` alone only covers reads). Client-side query budgets
  must stay below `TIMEOUT_MAX` or the server rejects the timeout — the error is
  "The query TIMEOUT parameter value cannot exceed the TIMEOUT_MAX configuration
  parameter" and the query never runs. The backend clamps every per-query timeout
  it sends to **`FALKORDB_SERVER_TIMEOUT_MAX_MS`** (default 180000), so this env
  var MUST be kept equal to the deployed `TIMEOUT_MAX`. It is wired in
  docker-compose (all FalkorDB-consuming services), the k8s `common-config`
  ConfigMap (base 180000; production-cluster overlay overrides to 120000 to match
  its shard args), and the Helm chart (`config.falkordb.serverTimeoutMaxMs`). See
  `docs/TOP_LEVEL_NODES_PERFORMANCE.md` for the incident this alignment fixes.
- **`FALKORDB_CLUSTER_NODE_TIMEOUT_MS`** must equal the shards'
  `--cluster-node-timeout` (15000 in this overlay). It is not only what a client
  is told to wait during a failover: every QUERY budget in the aggregation
  pipeline, read and write alike, is derived from it. `TIMEOUT_MAX` bounds how long the server will let
  a query run; `cluster-node-timeout` bounds how long the other masters will wait
  for this one before voting it out, and that is the smaller, binding number. A
  write allowed to approach it races the election and loses — the replica is
  promoted, this master is demoted mid-batch, and blocked clients return
  `-UNBLOCKED force unblock from blocking operation, instance state changed`
  with no pod having restarted. `clamp_write_budget` holds every query beneath a
  share of the window at the provider's read and write boundaries, so a batch
  that needs longer is halved by the pressure ladder and a scan that needs
  longer is narrowed by the scan ladder, instead of either costing the shard its
  master. An operator cannot raise a job's `writeTimeoutS` or `scanTimeoutS`
  past it. Reads are included because `-UNBLOCKED` reaches whichever client is
  blocked when the role changes, not only the one that caused it. The env is now a MIRROR, not the
  source: each provider reads `CONFIG GET cluster-node-timeout` from the node
  itself and prefers that, and when `FALKORDB_MODE=cluster` with neither
  available it assumes the Redis default and says so once at WARNING rather than
  running unclamped. Setting the env is still worth doing so the window is known
  before the first node answers. Leave it unset on a standalone or sentinel
  deployment, where nothing is clamped because there is no detector to outlive.
- **Advanced Search reads run on replicas, inside the same window.** Every read
  a search makes — the scan, counts, display-rule checks, exports, the property
  catalog, discovery, value pickers, name lookups and the Cypher console — goes
  to an in-step replica: never the master's turn in the read rotation
  (`FALKORDB_MASTER_READ_SHARE` does not apply), and never the master pin after a
  write. One statement may run there for **two thirds of
  `cluster-node-timeout`** (10 s at 15000). A search that needs longer runs as
  many such statements: it keeps its progress through a failover and finishes.
  When no replica can answer, the master takes the read under the write share,
  two fifths (6 s).
  - *Why.* A read holds its graph's read lock, and a write that arrives meanwhile
    waits for it on the node's main thread: the node answers nothing, the
    cluster bus included, until the read ends. Measured on a 3 masters × 2
    replicas cluster (FalkorDB 4.18.11, a 15 s window): a 25 s read on a master,
    with a write 2 s in, froze that master for 22.6 s; the cluster failed it
    over, and the write it had acknowledged was lost. The same read on a replica
    left the master taking the write in 0.01 s; the replica was flagged failed
    at 20 s and recovered on its own when the read ended. Inside two thirds of
    the window, a replica held up like that is never flagged.
  - *Longer statements.* Raise `--cluster-node-timeout` and
    `FALKORDB_CLUSTER_NODE_TIMEOUT_MS` together: 30000 allows 20 s statements,
    45000 allows 30 s. The cost is a slower failover when a master really dies;
    search never runs on a master, so it never needs the window for itself.
  - *Queries that run as one statement.* A Cypher query in the console and a
    path search can't be split, so on a cluster they stop at the same limit
    (10 s at 15000, 6 s on a master), whatever `NATIVE_QUERY_MAX_TIMEOUT_MS`
    allows. A longer window is the only way to give them longer.
  - *More concurrent searches.* Search capacity is the replicas' query threads,
    so add replicas per shard (each adds `THREAD_COUNT` threads). Measured on a
    ~5M-entity graph (1.5M nodes, 3.8M edges), one search over the whole data
    source — text, tag, property or two conditions — took 2–4 s of replica CPU,
    so each replica core finishes about one such search every 3 s; a graph lives
    on one shard, so it is that shard's replicas that count. A replica kept
    for search can be set to `cluster-replica-no-failover yes` so that its
    pauses never touch failover. Size `repl-backlog-size` for the writes a
    replica may queue during a long statement, so that it catches up with a
    partial resync instead of a full one.
- **`MAX_QUEUED_QUERIES`** bounds queue depth so stampedes fail fast with an error
  instead of building a doomed backlog behind a slow query.
- **`QUERY_MEM_CAPACITY`** kills runaway queries at the configured byte ceiling
  before the kernel OOM-kills the whole pod. Overridable without restating the
  whole args string: `FALKORDB_QUERY_MEM_CAPACITY` in compose and in the k8s
  base StatefulSet (expanded into `FALKORDB_ARGS` via `$(VAR)`).
- **`maxmemory` / `maxmemory-policy noeviction`** (via `REDIS_ARGS`, not
  `FALKORDB_ARGS`): the INSTANCE-level ceiling. `QUERY_MEM_CAPACITY` bounds one
  query; only `maxmemory` bounds the dataset itself, and without it graph growth
  eventually OOM-kills the pod. `noeviction` makes writes fail loudly at the
  ceiling (FalkorDB data must never be silently evicted). Size it with the
  formula below — **not** at a flat 75% of the pod limit, which double-books
  the same headroom that query memory needs.

### Sizing: the ceilings share ONE budget

`maxmemory`, `QUERY_MEM_CAPACITY` and the replication buffers are not
independent. Query memory is charged **per concurrent query, on top of the
dataset**, and replication buffers are charged on top of both — all inside
the same container limit:

```
container_limit  >=  1.25 x maxmemory                      # dataset + fragmentation + AOF-rewrite COW
                  +  concurrent x 1.3 x QUERY_MEM_CAPACITY # in-flight queries
                  +  repl-backlog-size                     # allocated once replication is in use
                  +  replicas x replica-output-buffer-hard # worst case before a replica is dropped
                  +  256Mi                                 # server overhead (1Gi for instances >= 32Gi)
```

- **`concurrent`** is at most `THREAD_COUNT` (FalkorDB's parallel execution
  width). In practice 2 is the realistic planning figure: the app sheds above
  `PROVIDER_MAX_CONCURRENCY` and `AGGREGATION_EXTRACT_CONCURRENCY` defaults to 1.
  Plan for `THREAD_COUNT` if you run interactive traffic against a
  materializing instance.
- **The 1.3** is the reply buffer. FalkorDB materializes a query's ENTIRE result
  set inside the tracked per-query budget (it does not stream), then serializes
  the same rows into the client reply buffer — which is Redis-core memory and
  is **not** counted against `QUERY_MEM_CAPACITY`. Peak RSS per query therefore
  exceeds the ceiling you configured.
- **The replication terms are what a MASTER with replicas costs.** The backlog
  (`repl-backlog-size`) is allocated and stays; an output buffer is per replica
  and grows only when that replica falls behind — but it may reach its **hard**
  limit before the master drops the replica, and that is the case you must have
  room for. Budgeting the soft limit instead inverts the protection: the point
  of the buffer limit is to lose a replica rather than the master, and a
  container that OOM-kills first loses the master anyway.
  On a **replica** pod the buffers cost nothing until it is promoted, but plan
  the same figure — every pod runs the same manifest, and a promoted replica
  becomes a master with buffers under the same limit. Replicas also serve
  read-only queries (see `AGGREGATION_PIPELINE.md`), so their query-memory term
  is real, not spare.
- **A shard with no replicas drops both replication terms.** Single-node and
  dev deployments size on the first three lines only.

**Worked example 1 — the k8s base / Helm defaults** (single node, no replicas):
`1.25 x 6gb + 2 x 1.3 x 512Mi + 256Mi ~= 9.1Gi`, which is why `limits.memory`
is **10Gi**. The previous 8Gi booked the entire non-`maxmemory` remainder for
fragmentation and left nothing for query memory at all.

**Worked example 2 — the production cluster overlay** (3 shards x 1 master +
2 replicas, `n4-highmem-8`, `limits.memory` **56Gi**, `THREAD_COUNT 6`):

| Term | Figure | GiB |
| :--- | :--- | ---: |
| Dataset | `1.25 x 32gb` | 40.0 |
| Query memory | `6 x 1.3 x 1gb` | 7.8 |
| Replication backlog | `repl-backlog-size 1gb` | 1.0 |
| Replica buffers | `2 replicas x 2gb hard` | 4.0 |
| Server overhead | instance >= 32Gi | 1.0 |
| **Needed** | | **53.8** |
| **Limit** | | **56.0** |

Two pairings that do NOT fit, and why they are worth knowing:

- `maxmemory 40gb` with `QUERY_MEM_CAPACITY 2gb` — the shipped values before
  this was checked — needs **66.6 GiB** against a 56 GiB limit even ignoring
  replication. A shard under load could be OOM-killed by the kubelet while
  every figure inside Redis looked healthy.
- `maxmemory 32gb` with `QUERY_MEM_CAPACITY 1.5gb` needs 52.7 GiB by the first
  three lines and **57.7 GiB** once the replication buffers are counted. It is
  the near miss this table exists to catch: raising replication buffers is a
  memory decision, not just a durability one.

> **The in-app guard counts your replication — when the node will say.**
> *Adjust limits* on Admin → Graph store refuses a `QUERY_MEM_CAPACITY` raise
> the container cannot back, and it applies the **whole** rule above:
> `validate_limits` passes the backlog size, the connected replica count and
> the replica output-buffer hard limit from that node's own `INFO` and
> `CONFIG GET` into the formula. **Do not subtract the replication terms from
> the container figure you type in** — an earlier revision of this callout said
> to, and doing it now double-subtracts ~5 GiB on a cluster shard and refuses a
> ceiling that fits.
>
> The residual gap is silent, which is why it is stated here. All three
> replication inputs default to **zero**: a node whose `INFO`/`CONFIG` read
> fails or is blocked — a managed instance, a permissions change, a timeout
> mid-sweep — is planned by the single-instance rule alone, under-booking by
> those same ~5 GiB, and the refusal (or approval) names no reason for the
> difference. Before trusting a raise that only just fits, check that the node
> shows its replicas and its buffer limits on Admin → Graph store; if it shows
> neither, size with the table above by hand.

**Raising `QUERY_MEM_CAPACITY` alone converts a caught query error into an
OOM-killed pod.** Raise the container limit with it, and prefer lowering
`maxmemory` only on a fresh instance — on a live one, a ceiling below current
usage denies every write under `noeviction`.

> **It is rarely the right first lever.** A "Query's mem consumption exceeded
> capacity" failure means one query asked for too many rows, not that the
> instance is short of memory. The aggregation pipeline reacts by reading
> serially, switching the RECONCILE scan (its widest projection: 11 columns
> including `aggKey` and the `sourceEdgeTypes` array) to a keys-only two-pass
> strategy, and halving its scan range down to one row
> (`AGGREGATION_SCAN_SHRINK_FLOOR`, default 1), so a job absorbs this on its
> own and reports what it adapted to in `run_stats.adapted`. When it fails
> terminally, a SINGLE ROW of one projection is larger than the ceiling — the
> message names it — and raising the ceiling, with the container limit, is
> then the only lever. The ceiling is read into `run_stats.query_mem_capacity`
> and shown on the capacity card as *per-query limit*.
>
> **Both `QUERY_MEM_CAPACITY` and `TIMEOUT_MAX` can be changed at runtime**
> from **Infrastructure → Memory headroom → Adjust graph store limits**
> (system administrators). The dialog applies the formula above before it sets
> anything — enter the container limit, or set
> `FALKORDB_CONTAINER_MEMORY_BYTES` to prefill it — sets the value with
> `GRAPH.CONFIG SET`, reads it back, and hands over the `FALKORDB_ARGS`
> fragment that makes it permanent: a runtime change lasts until the server
> restarts. The application clamps its per-query timeouts to the `TIMEOUT_MAX`
> it reads from each node; `FALKORDB_SERVER_TIMEOUT_MAX_MS` is only the
> fallback until a node has been read, so keep it equal to the launch value.

### The rebuild reads `maxmemory` before it writes

`maxmemory` is not only the ceiling writes fail at — it is what the
aggregation write budget plans against. Before storing rollups, a rebuild
reads `INFO memory` on the one shard that owns the graph (a graph key never
spans shards) and proceeds only while the NEW `:AGGREGATED` edges fit under
`AGGREGATION_SHARD_RESERVE_PCT` (20%) of `maxmemory`, at a bytes-per-edge
figure it calibrates from its own runs; otherwise it refuses before writing,
naming the shard, the bytes needed, what was free and the shortfall. So:

- **Set `maxmemory` on every instance you want measured.** Without it (the
  `deploy/topologies/docker-compose.falkordb-*.yml` files do not pass it) the
  budget cannot read headroom and falls back to the static edge cap
  `AGGREGATION_MAX_MATERIALIZED_EDGES`, and the refusal says so. That cap no
  longer has a fixed default: it derives from how much a rebuild could write
  inside `AGGREGATION_JOB_MAX_WALL_SECS` (15,552,000 edges at the shipped 24
  hours), so raising or lowering the job wall clock moves it. Set the env var
  only to override that deliberately.
- **Adding memory to a shard is enough.** Raise `maxmemory` (live, via
  `CONFIG SET`, sized per the formula above) and the next rebuild sees it —
  no application setting has to move. Lower the reserve, or clear an explicit
  `maxMaterializedEdges` ceiling in Defaults, only if a refusal says one of
  them governed.
- **The reserve is the headroom that stays yours.** It is what keeps a large
  rebuild from taking the room live queries and the other graphs on that
  shard need — under `noeviction` a full shard fails every graph's writes.

Sizing, the tuning knobs and the exact rule live in
`docs/AGGREGATION_PIPELINE.md` (§ Semantics, "The budget is MEASURED from the shard that owns the graph", and § Tuning).