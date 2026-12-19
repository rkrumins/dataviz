# S0 findings — what FalkorDB can do for uncapped, typed property search

The S0 spike measured the building blocks of the search engine before it is
built: which statement shapes FalkorDB 4.18 executes well, which it
executes wrongly, and what they cost on a million-node graph. Every
number below comes from the committed scripts, and every predicate in
them is compiled by the real compiler (`falkordb_deep_search._Compiler`),
so the timings are for the typed Cypher that production runs.

- Seed a graph: `backend/scripts/seed_search_bench.py`
- Measure it: `backend/scripts/bench_search_engine.py`

## Decisions

These are the choices the measurements support. Section 12 describes
the engine built on them.

1. **Scan a label in ID ranges, 50k nodes per chunk, two chunks at a
   time per interactive search.** A labelled `ID(n)` range is a seek
   (`Node By Label and ID Scan`). Chunk width does not change
   throughput (about 1M nodes/s per engine thread for a cheap
   predicate). Small chunks report progress sooner, cancel sooner, and
   never hold an engine thread for long. With 50k chunks, the p95
   chunk takes 60–185 ms; only property-name patterns take longer
   (527 ms).
2. **One statement per chunk returns the exact count and the ordered
   top-k.** Use `ORDER BY` on a `WITH`, then
   `count(*), collect(...)[..k]`. The collect holds at most one
   chunk's matches, so memory stays bounded. It was never slower than
   two separate statements, and was up to 1.9× faster.
3. **Every sort key is computed in Cypher, and Python merges the
   chunks' top-k by the same keys.** FalkorDB orders strings by bytes,
   exactly as Python orders `str`. It cannot order large integers,
   though: `ORDER BY`, `>`, `max` and `min` all wrap. So a number sorts
   by its sign first, then its value.
4. **A view's roots are sought by ID, never by an unlabelled
   `root.urn IN` anchor.**
   - Small subtrees are walked in one statement: a 104k-node subtree
     plus the predicate takes 172 ms.
   - Large ones are clamped per chunk with an upward containment check
     after the predicate.
   - A bounded walk decides which applies: 57 ms to learn that a
     subtree has more than 50k nodes.
5. **Rule counts run one `WHERE` count per rule.** Ten rules over
   949k nodes take 3.91 s at 4 concurrent. Summing all ten in one scan
   takes 38.15 s, because projections do not short-circuit.
6. **Membership uses boolean projections, each wrapped in
   `ANY(_z IN [0] WHERE …)`.** FalkorDB short-circuits inside the wrap.
   1,000 URNs × 10 rules take 36 ms (65 ms unwrapped).
7. **Two things need the P3 property catalogue at this scale.**
   Property-name patterns (`keys(n)`) cost 4.3 s per million nodes,
   and value suggestions 1.0–1.5 s. The catalogue resolves name
   patterns to concrete keys and serves top values. The live scan
   stays as a top-up.
8. **A list of node IDs is sought with
   `UNWIND $ids AS i MATCH (n) WHERE ID(n) = i`.** `ID(n) IN $list` is
   an all-node scan.

## 1. Environment

| | |
|---|---|
| Engine | FalkorDB 4.18.3 (module `graph` ver 41803) from `falkordblite` 0.10.0, on Redis 8.6.2. CI's live job pinned 4.18.11 then, and runs 4.22.6 now (§15 says where they differ). |
| Machine | 4 vCPU, 15 GB RAM, `THREAD_COUNT` 4 |
| Graph `bench_1m` | 1,000,000 nodes: Domain 50, Container 500, Dataset 50,000, SchemaField 949,450 |
| Edges | 999,950 `CONTAINS` (one parent each) and 474,725 `TRANSFORMS` |
| Memory | 1.09 GB used (graph 548 MB; SchemaField attributes 303 MB) |
| Seeding | 65 s |

Node IDs are dense and in creation order, so each label occupies a
contiguous band. SchemaField, for example, holds IDs 50,550–999,999.

Every node carries the platform fields the provider writes: `urn`,
`displayName`, `qualifiedName` and `searchableText`, with a range index
on `urn` per label. It also carries the typed user properties the
reported failures involve:

| Property | Values |
|---|---|
| `gvHash` | int64 across the whole range |
| `sourceId` | numeric text |
| `code` | zero-padded text |
| `score` | floats |
| `owner` | text; 5,000 values, Pareto-skewed |
| `labels` | lists |
| `mixed` | a number, or text |
| `updated` | ISO timestamps with and without offsets, some date-only |
| `isPii` | a boolean, or the text "true" / "false" |
| `tier` | text; missing on a fifth of nodes |
| `rowCount` | int (datasets only) |

To reproduce:

```sh
python -m backend.scripts.seed_search_bench --nodes 1000000 --graph bench_1m
python -m backend.scripts.bench_search_engine --graph bench_1m --width 50000
```

## 2. Assumptions checked

Plans were read with `GRAPH.EXPLAIN`.

| # | Assumption | Result | Consequence |
|---|---|---|---|
| A1 | A label-less `ID(n)` range is a seek | Yes: `NodeByIdSeek` | Gate mode is possible, but not needed (A2 holds) |
| A2 | A labelled `ID(n)` range is a seek | Yes: `Node By Label and ID Scan`. It stays a seek with extra predicates (`Filter` above it). | The per-label chunk scan |
| A1b | `ID(n) IN $list` seeks | **No**: `All Node Scan` + `Filter` | Use `UNWIND $ids AS i MATCH (n) WHERE ID(n) = i` (`NodeByIdSeek` per ID). 104k member IDs + predicate: 208 ms |
| A3 | Edges can be chunked by source-node ID | Yes: `NodeByIdSeek` / label-and-ID scan, then `Conditional Traverse` | P5b edge scans |
| A5 | Per-label `n.urn IN $param` is an index scan | Yes: `Node By Index Scan`, and also `UNWIND $u AS x MATCH (n:L {urn: x})` | Membership, root and visible lookups |
| A6 | The range index serves `=`, `IN` and ranges | Yes. `STARTS WITH` and `<>` are not served. A correlated `r.urn IN bucket` inside `CALL {}` is **not** served (label scan). | Only parameter lists, never correlated lists; typed comparisons use no index (P7) |
| A7 | Upward ancestry is affordable | 1,000 URNs, `<-[:CONTAINS*1..12]-`: 26 ms warm (80 ms cold) | Ancestor badges and scope clamps |
| A8 | Ordered top-k and count in one statement | Yes: `ORDER BY` on a `WITH`, then `collect` keeps the order. An `ORDER BY` on a `RETURN` after an aggregation is dropped. | Decision 2 |
| A9 | Conversions and text functions on every stored kind | Many sharp edges (section 3) | The typed compiler (`falkordb_typed_ops.py`) |
| A10/A11 | `keys(n)` and dynamic `n[$k]` work | Yes. `keys(n)` over every node costs 4.3 s per 1M. | P3 catalogue |
| A12 | Full-text indexes | `db.idx.fulltext.createNodeIndex` / `queryNodes` work; the index populates asynchronously | P5c stays optional |
| A13/A16 | Throughput with parallel chunks | ×4 concurrent ≈ 3.5× sequential on 4 threads (section 5). Not measured against canvas load. | 2 per interactive search, not 4 |
| A14 | Boolean projections for membership | Work. Wrapped in `ANY(_z IN [0] WHERE …)` they short-circuit and run 1.8× faster. | Decision 6 |
| A15 | Native edge properties | Not measured (P5b) | — |
| A17 | A label-bucketed root union | `UNWIND $buckets … CALL { WITH b MATCH (r:L) WHERE r.urn IN b }` is a label scan | Resolve roots per label with parameter lists, then seek them by ID |
| A18 | Collation parity with Python | Yes: `ORDER BY` and `>` on strings are byte-wise, identical to Python's `sorted(str)` (checked on ASCII, Latin-1, Greek, CJK, NBSP, İ) | Python can merge the chunk top-ks |

## 3. Engine behaviours

These shape the typed compiler. Each one broke a query before it was
handled. `falkordb_typed_ops.py`'s docstring and
`tests/test_typed_compiler.py` hold them as rules, and the live parity
test (`tests/integration/test_search_semantics_live.py`) checks 739+
comparisons against the Python reference evaluator.

**Evaluation**
- `CASE` evaluates every branch, so a guard must sit inside the
  function argument, not around the call.
- `AND` / `OR` short-circuit in a `WHERE` and inside
  `ANY(… WHERE …)`, but not in a `RETURN` or `WITH` projection.
- Comprehension variables are not scoped: a bare `p` or `s` reads a
  path query's own variable. Every compiled variable is `_`-prefixed.

**Conversion**
- `toString`, `toLower`, `size` and `STARTS WITH` raise on the wrong
  type and abort the whole query. `toStringOrNull` is total.
- `toJSON(float)` prints `%.15g`; `toJSON(vector)` raises.
- `toFloat` and `toFloatOrNull` parse text at 32-bit precision
  (`0.1` → `0.100000001490116`). They also accept hex, `nan` and
  `inf`, and return null on overflow. Numeric text is therefore read
  as digits: `toIntegerOrNull` of the integer part, plus
  `split(…, '.')` / 10^k.
- `toIntegerOrNull` follows `strtoll`: leading whitespace and a sign
  are allowed, overflow gives null, and `'1.'` → 1 and `'.5'` → 0.

**Comparison and ordering**
- Integer ordering subtracts, so it wraps at the int64 extremes. This
  affects `>`/`<` (`9223372036854775807 > -1` is false), `ORDER BY`,
  list comparison, and `max`/`min`. Over a list holding ±2^63, ±2^62,
  small integers and 1.5, `max` returned 1.5 and `min` −4.6e18.
  Equality is exact.
- Ordering by `[sign, value]` is correct, because two values of the
  same sign never overflow when subtracted.
- `IN` finds NaN equal to everything, and `=~` is unsupported.

**Grouping and ordering by kind**
- `GROUP BY` merges equal numbers (1 and 1.0), but keeps `true`, `1`
  and `"1"` apart.
- Mixed kinds sort as List < String < Boolean < Number < null.

**Text functions**
- `trim` strips spaces only, and `toLower` maps case per character.
- `substring(x, null)` raises, and `split` keeps empty parts.

**Query syntax**
- `EXISTS { MATCH … }` does not parse.
- A pattern comprehension in a `WHERE` next to a `MATCH` filter fails
  with "Unable to resolve filtered alias". Project it on a `WITH`
  first, or use `WITH n MATCH (n)<-[…]-(r) WHERE …`.

## 4. The predicates on 1M nodes

`bench_search_engine --width 50000`. Columns:

- **capped**: today's `MATCH (n) WHERE … WITH n LIMIT 10000`, which is
  fast only because it stops.
- **exact**: one statement counting every match.
- **chunks**: SchemaField in 50k ID ranges, each returning its exact
  count and ordered top-50; the per-chunk counts must add up to the
  exact label count.

| Predicate | Matches | Capped (10k) | Exact, one statement | Chunks × 1 | Chunks × 4 | Chunk p95 | Sums agree |
|---|---:|---:|---:|---:|---:|---:|:---:|
| name contains (text) | 11,111 | 212 ms | 1.33 s | 1.36 s | 406 ms | 124 ms | yes |
| gvHash = exact int64 | 1 | 748 ms | 703 ms | 817 ms | 204 ms | 68 ms | yes |
| gvHash = int64 (auto, as text) | 1 | 946 ms | 910 ms | 990 ms | 264 ms | 60 ms | yes |
| gvHash contains '74' | 167,163 | 61 ms | 962 ms | 1.40 s | 381 ms | 98 ms | yes |
| sourceId > 50000 (numeric text) | 500,886 | 72 ms | 2.04 s | 3.02 s | 792 ms | 185 ms | yes |
| score between 0.2 and 0.3 | 99,822 | 123 ms | 878 ms | 1.18 s | 319 ms | 75 ms | yes |
| updated within last 30 days | 9,573 | 1.72 s | 1.78 s | 2.00 s | 479 ms | 148 ms | yes |
| labels has all (pii, gold) | 22,578 | 1.14 s | 2.87 s | 2.81 s | 717 ms | 170 ms | yes |
| owner is one of 3 | 564,287 | 21 ms | 1.07 s | 2.30 s | 590 ms | 146 ms | yes |
| tier is empty | 199,846 | 42 ms | 694 ms | 1.19 s | 324 ms | 90 ms | yes |
| isPii is true (mixed kinds) | 180,765 | 38 ms | 609 ms | 1.03 s | 327 ms | 89 ms | yes |
| has a property named *own* | 1,000,000 | 47 ms | 4.28 s | 6.14 s | 2.36 s | 527 ms | yes |
| RAW `n.tier = 'gold'` | 266,796 | 22 ms | 322 ms | 886 ms | 262 ms | 64 ms | yes |
| RAW `n.score > 0.5` | 500,297 | 11 ms | 235 ms | 1.41 s | 436 ms | 100 ms | yes |

How to read it:

- **Every typed comparison finds its exact answer on a million nodes in
  0.2–0.8 s at 4 concurrent**, with every chunk under 200 ms at p95.
  The one exception is the property-name pattern, which needs P3.
- **The cap was never a speed-up for a selective predicate.** For
  `gvHash = X`, `updated within 30 days` and `labels has all`, the
  capped scan cost as much as the exact one, because it had to read
  the whole graph before 10k matches existed. The cap only made broad
  predicates look fast, by returning a wrong count.
- **Typed comparisons cost 1–3× a raw comparison.** Each stored kind
  takes its own `typeOf`-gated branch, and `WHERE` short-circuits the
  others.

Other statements:

| Statement | Time |
|---|---:|
| Membership: 1,000 on-screen URNs × 10 rules, plain projections | 65 ms |
| Membership: 1,000 on-screen URNs × 10 rules, each wrapped in `ANY(… WHERE …)` | 36 ms |
| 10 rule counts over SchemaField, one `WHERE` count per rule, 4 concurrent | 3.91 s |
| 10 rule counts in one SchemaField scan, summed in projections | 38.15 s |
| Value suggestions, `owner` q='' (top 25, complete) | 1.03 s |
| Value suggestions, `owner` q='ml' | 1.51 s |
| Value suggestions, `labels` q='' | 1.24 s |
| Value suggestions, `sourceId` q='12' | 1.46 s |
| Upward ancestry for 1,000 URNs | 26 ms |

On the first 100k SchemaField IDs, the ten rules cost:

| Form | Time |
|---|---:|
| Summed in one scan | 7.56 s |
| Each wrapped in `ANY(… WHERE …)` and summed | 4.10 s |
| Ten separate `WHERE` counts | 0.78 s |

Every form returned the same ten counts.

## 5. Chunk width and concurrency

`score between 0.2 and 0.3` over SchemaField:

| Width | × 1 total | × 2 total | × 4 total | Slowest chunk (× 4) | Chunks |
|---:|---:|---:|---:|---:|---:|
| 25,000 | 986 ms | 523 ms | 266 ms | 38 ms | 40 |
| 50,000 | 1,001 ms | 560 ms | 255 ms | 57 ms | 20 |
| 100,000 | 983 ms | 485 ms | 323 ms | 143 ms | 10 |
| 200,000 | 942 ms | 536 ms | 368 ms | 240 ms | 5 |
| 500,000 | 926 ms | 476 ms | 468 ms | 468 ms | 2 |

- Throughput does not depend on width, and concurrency scales up to
  the engine's threads.
- Wide chunks only lengthen the slowest chunk. That is the latency
  every other reader queues behind, and the granularity of progress
  and cancellation.
- 50k is the widest width whose slowest chunk stays well under 100 ms
  for a cheap predicate.
- Two in flight per search leaves the other threads to the canvas and
  to other searchers.

## 6. Count and top-k: one statement or two

SchemaField, 4 concurrent. Separate statements are a `count` and an
`ORDER BY … LIMIT 50`. One statement is
`ORDER BY` + `count(*), collect(…)[..50]`.

| Predicate | Width | Count | Top-50 | Both, one statement |
|---|---:|---:|---:|---:|
| owner is one of 3 (564k) | 200k | 369 ms | 351 ms | 806 ms |
| sourceId > 50000 (501k) | 200k | 701 ms | 774 ms | 1,114 ms |
| name contains (11k) | 200k | 487 ms | 481 ms | 490 ms |
| owner is one of 3 (564k) | 50k | 304 ms | 423 ms | 696 ms |
| sourceId > 50000 (501k) | 50k | 521 ms | 594 ms | 892 ms |
| name contains (11k) | 50k | 353 ms | 341 ms | 374 ms |

At 50k the single statement costs no more than the pair, and a
selective predicate costs half as much. The collect holds one chunk's
matches (at most 50k rows), so its memory is bounded by the width.
Projecting the sort keys on a `WITH` before `ORDER BY` costs the same
as ordering by the node's properties.

## 7. View scope: walking a subtree or clamping each chunk

The scope is the descendants of the view's roots (`CONTAINS*0..12`).
In `bench_1m` each Domain holds about 20k nodes. The predicate is
`score between 0.2 and 0.3`.

| Shape | 5 roots (104k subtree) | 50 roots (1M subtree) |
|---|---:|---:|
| Labelled walk, count the subtree | 127 ms | 1.28 s |
| Labelled walk + predicate, count | 172 ms | 1.73 s |
| Unlabelled root walk + predicate (today's shape) | 448 ms | 2.18 s |
| Walk returning member IDs | 225 ms | 2.64 s |
| Member-ID seeks, 50k per statement | 208 ms | 1.77 s |
| SchemaField chunks + `WITH n MATCH (n)<-[:CONTAINS*0..12]-(r) WHERE ID(r) IN $roots` | 1.15 s | 1.34 s |
| SchemaField chunks + the same check as a pattern comprehension | 2.09 s | 2.39 s |
| Bounded walk, `LIMIT 50,001` | — | 57 ms |
| Bounded walk, `LIMIT 300,001` | — | 400 ms |

(Chunk rows are sequential; ×4 divides them by about 3.5.)

- An unlabelled root anchor scans every node to find a handful of
  roots. That costs +0.28 s per million nodes before the walk starts.
- A walk costs in proportion to the subtree, and a clamped chunk scan
  in proportion to the label. So a small scope in a large graph should
  be walked, and anything else chunked.
- A walk bounded by `LIMIT` stops early, which makes it a cheap test
  of which case applies.
- The upward clamp runs only on nodes that already passed the
  predicate. It is exact for nested roots and for a containment graph
  that is not a tree, and chunks never double-count, because each
  node lives in exactly one ID range.

## 8. Against the targets

The plan's targets assume 8 vCPU and `THREAD_COUNT` 6. This machine
has 4 and 4.

| Operation | Target at 1M | Measured at 1M | Status |
|---|---|---|---|
| First response (provisional or final) | ≤ 0.5 s p95 | First 50k chunks return in 60–185 ms | Met, with the progressive response |
| Exact sorted page 1 + exact count | ≤ 1 s | 0.20–0.79 s; property-name pattern 2.36 s | Met, except name patterns (P3) |
| Membership, 1,000 URNs × 10 rules | ≤ 150 ms p95 | 36 ms | Met |
| 10 rule counts | ≤ 1.5 s | 3.91 s (949k nodes, 4 concurrent) | **Not met.** Cache per (rule, scope, data version); count the rules a user is looking at first; run counts in the background. |
| Value typeahead | ≤ 300 ms | 1.0–1.5 s | **Not met.** P3 catalogue top values. |
| Catalogue build, export, canvas regression | — | Not measured | P3, P6, load test |

At 10M nodes the costs scale linearly: exact page 1 plus count would
take about 2–8 s at 4 concurrent over 200 chunks of 50k. That is why
the engine reports progress and returns provisional hits.

## 9. Not measured, or still open

- **10M nodes.** The claims above are extrapolated linearly from 1M.
- **Interference with canvas reads while chunks run.** That is the
  load test's job (P7). The chunk width and the 2-per-search default
  are what keep it bounded.
- **Edge-property mirroring (A15)** and **full-text relevance (A12)**
  belong to P5.
- **Stability across FalkorDB versions.** CI's live job runs the
  parity suite on 4.18.11, and the ordering and short-circuit
  behaviours above should be re-checked there on every engine upgrade.

## 10. Relevance without regular expressions

FalkorDB has no regular expressions, so relevance cannot be ranked
the way `_score_hit` ranks it. Today's ranking scores each match by
tier (exact 100, prefix 60, word 40, substring 20) times a field
weight (displayName 1.0, qualifiedName 0.5, property 0.5,
description 0.4). The word tier uses `(?<!\w)`.

The engine computes the same tiers and weights in Cypher over
displayName, qualifiedName, description and the properties the
predicate compares. The one approximation is the word tier: it treats
a character as a word character when it is ASCII alphanumeric, `_`,
or a cased letter (`toLower(c) <> toUpper(c)`). Uncased scripts and
non-ASCII digits can therefore rank at the word tier where Python
would say substring.

The order is the Cypher key's. The `score` on each hit is still
computed in Python from the hydrated node, as today. A difference
between the two changes an annotation, never the order of the list or
which page a hit lands on.

## 11. Why sessions are driven by requests

The plan's engine keeps a search session's state in Redis. S0 settles
how its work gets done: **only while a request is waiting for it**.
There is no background runner.

1. The first request scans chunks until its wait budget is spent.
2. It commits each chunk's count and top-k to the session.
3. It returns the provisional page with its progress.
4. Each follow-up (`GET /search/sessions/{id}?wait=…`) takes the
   session's lease and continues from the chunks not yet done.

This buys four things:

- **Cancellation is free.** A client that stops asking stops the scan
  within one chunk (≤ 200 ms), so there is no idle timer.
- **Identical searches share work.** A second request for the same
  session finds the lease held and returns the newer state.
- **A crash loses at most one hop.** Progress is committed per chunk,
  and a lease that outlives its process expires.
- **Any process can continue any session**, because the state lives
  in Redis. Without Redis (quickstart) the state is process-local.

A session keeps whole pages of rows in order, at least 1,000. The pages
after the first are then slices of a finished session, not new scans. A
page past the rows it holds starts a keyset session after the last key
it has.

## 12. The engine as built (P2a)

The code is in `backend/app/providers/falkordb_search/`, and the
settings are `DEEP_SEARCH_ENGINE`, `DEEP_SEARCH_CHUNK_*`,
`DEEP_SEARCH_SESSION_*` and `DEEP_SEARCH_WALK_MAX`. Setting
`DEEP_SEARCH_ENGINE=legacy` restores the capped engine.

**Units**

The planner cuts each label into bands of about 50k of its nodes. Two
cheap reads size the bands:

- `db.meta.stats()` gives every label's count in about 1 ms;
- each label's first node ID comes from one `UNION ALL` statement (3 ms
  for four labels).

The first band starts at 0 and the last is open-ended, so the bands
cover the label even if the estimate is wrong. A band that runs out of
time or memory is split in half and retried; an open-ended band is cut
at its estimated end and stays open above it. A label with no nodes has
no band.

A range unit runs one statement:

```cypher
MATCH (n:L) WHERE ID(n) >= $_lo AND ID(n) < $_hi AND NOT (n:Earlier …)
  AND n.urn IS NOT NULL AND (<predicate>) <clamps> <withinHops>
WITH n, <keys> ORDER BY <keys>
WITH count(*) AS _c, collect([<keys>]) AS _rows
RETURN _c, _rows[..$_k]
```

The last key is always the urn, so a row never carries a node ID and
stays meaningful to hydrate whatever happens to the IDs. A walk unit
counts and ranks in two statements, because a subtree can be larger than
a chunk. A later page filters after the cursor's keys in one `WITH` and
orders in a second: a `WITH`'s `WHERE` applies after its `ORDER BY` and
`LIMIT`.

**Sort keys**

| Sort | Keys |
|---|---|
| relevance | the `_score_hit` score (section 10), descending; the display name; the urn |
| displayName / qualifiedName | the lower-cased text in `sortDir`; the urn ascending |
| a property | kind (numbers and booleans before text), sign, number, lower-cased text, each in `sortDir`; the urn ascending |

An exact-match leaf that every match must satisfy scores the same on
every row, so it becomes a constant rather than work per row. That
halved the slowest search below (`owner in 3`: 6.4 s → 3.4 s).

**Scope**

- **Visible URNs**: per-label `n.urn IN $_visible` index lookups.
- **View roots and `descendantOf` sets**:
  1. Each set is resolved to node IDs through the per-label urn index.
  2. A walk bounded at `min(walk_max, max(width, nodes ÷ 8))` sizes each
     set's subtree.
  3. The smallest set under the bound is walked in one unit, and the
     other sets clamp it.
  4. Otherwise, a set of up to 64 roots clamps range units.
  5. A larger set is walked in buckets of 32 roots, after dropping roots
     inside other roots. Containment is a tree, as
     `_get_ancestor_chain` already assumes.
- **`withinHops`**: the capped engine's continuation, after the clamps.
- **No roots**: the view's entity types, matched case-insensitively
  against the live searchable labels — or the ontology's types, or
  every label.

The plan lives in its session.

**Sessions**

- A session's id is a hash of the query (predicate, resolved scope and
  its hash, order, facets, rows kept), the data version, and the keyset
  position.
- It holds the pending units, the running count, and the merged rows.
- Each request takes the lease, runs units two at a time until its wait
  is spent, and commits. A request always runs at least one wave, so a
  client polling with no wait still makes progress.
- A client that sends `sessionId` finishes its session on the data it
  started on, and is told `stale` if the data has changed.
- A failed session is not kept, so the next request starts clean.

**Facets**

The `ancestor` facet (the canvas's "N matches inside" badges) is
tallied by the scan itself:

- Each first-page unit runs one more statement. It walks the unit's
  matches up their containment and counts them per ancestor and entity
  type. `count(DISTINCT n)` means a match reached down two paths counts
  once.
- The tally is committed with its unit, in the same Redis transaction
  as the session, which WATCHes the lease. Each unit is counted exactly
  once, even when the lease changes hands mid-scan.
- The facet lists the `maxBuckets` fullest ancestors. Any other
  container's count is read from the session with
  `POST /search/ancestor-counts`. So every container on screen gets its
  exact count, not only the fullest ones.

Measured on `bench_1m`, with the tally run one chunk at a time:

| Predicate | Matches | One statement (before) | Tallied in 50k chunks | Containers holding matches |
|---|---:|---:|---:|---:|
| name contains `field_12` | 11,111 | 1.65 s, 10,536 buckets | 1.52 s | 10,536 |
| gvHash contains `74` | 167,163 | 2.85 s, capped at 20,000 buckets | 4.49 s | 48,462 |
| sourceId > 50000 | 500,886 | 6.70 s, capped at 20,000 buckets | 11.70 s | 50,544 |

- The one statement grows with the match set until it misses its time
  budget.
- At 20,000 buckets it already left out about 60% of the containers
  holding matches on the broad predicates.
- The tally never runs a statement bigger than one chunk: 0.7 s at most
  here. The engine runs two chunks at a time.
- A broad search's tally on 1M nodes holds about 3 MB in Redis, for as
  long as its session lives.

The other facets still come from the capped engine's statements. They
are computed once per session, in the background of the request that
claimed them. The page reports `running` until every facet is ready. A
facet that fails comes back empty, and a note in the page's diagnostics
says why.

**Response**

- `status` (`running` / `complete`) and `countStatus` (`exact` /
  `lowerBound`).
- `progress` (`scanned`, `total`, `matched`), `sessionId`,
  `dataVersion` and `stale`.
- `truncated` and `deadlineExceeded` are set only when a request
  without `waitMs` runs out of time. The request can be sent again with
  its `sessionId` to finish.

**End to end on `bench_1m`**

Measured through `execute_session_search`: 2 chunks in flight, 4 engine
threads, `waitMs` 500, 50 hits hydrated per answer, polling with
`sessionId` until complete.

| Predicate (order) | Matches | First answer | Exact and complete | Requests |
|---|---:|---:|---:|---:|
| name contains `field_12` (relevance) | 11,111 | 643 ms | 2.41 s | 4 |
| gvHash = exact int64 (relevance) | 1 | 565 ms | 1.73 s | 3 |
| gvHash contains `74` (relevance) | 167,163 | 546 ms | 2.16 s | 4 |
| sourceId > 50000 (relevance) | 500,886 | 762 ms | 3.63 s | 5 |
| score between 0.2 and 0.3 (name) | 99,822 | 610 ms | 2.44 s | 4 |
| updated within 30 days (relevance) | 9,573 | 573 ms | 2.25 s | 4 |
| owner in 3 (relevance) | 564,287 | 595 ms | 3.43 s | 5 |
| tier is empty (name) | 199,846 | 843 ms | 2.05 s | 3 |
| any field contains `field_1` (relevance) | 111,111 | 1,369 ms | 4.71 s | 5 |

Ordering a match set costs more than counting it. On a 50k chunk with
30k matches:

| Work on the chunk | Time |
|---|---:|
| Count | 51 ms |
| Order by urn | 90 ms |
| Order by name | 168 ms |
| Order by relevance | 432 ms |

The relevance score's word tier is the dearest part, about 2 µs per
row per field. Running 4 chunks in flight instead of 2 roughly halves
every "complete" time above, at the cost of the engine threads that
canvas reads share.

Walking pages past the rows a session holds costs one full scan each:
about 1.2 s per page for 100k broad matches on 200k nodes. Taking every
match out of a large result is the export job's task (P6).

## 13. The property catalog (P3)

`POST /search/catalog` reads every entity in a view's scope. It uses the
same units, sessions and leases as a search. For each key it keeps:

- how many entities carry it, per entity type and per stored kind
  (`typeOf`);
- its exact numeric bounds, split by sign as in §3;
- its values with exact counts, up to 1,000 distinct values;
- keys demoted to `propertiesRaw`, counted as `residual`;
- tags, counted per tag. Each distinct stored tag set is parsed once and
  counted for every entity that holds it.

**Why read it on demand rather than in a background job.** The plan
first had an insights job writing Postgres. That design would describe
the data source, not the view. It would need its own schedule and
tables, and it would still be stale between runs. A catalog read on
demand is exact for the view's own scope. It is kept per scope and data
version:

- For `catalog_reuse_seconds` (10 minutes) after the data changes, the
  last complete catalog is served, marked `stale` with its `asOf` time.
- `refresh` reads the view again.

**Per unit.** Four statements run together: entity counts, keys and
kinds, residual keys, and tag sets. Then two more run together: value
counts for the keys still under the cap, and bounds for the keys that
hold numbers.

A key seen for the first time is probed on 2,000 entities. If it has
more than 1,000 distinct values there, it is high-cardinality straight
away and its values are never counted across a whole unit.

Measured on `bench_1m` (2 units in flight, 4 engine threads):

| | |
|---|---:|
| First answer | 3.4 s |
| Complete | 22.2 s, 11 requests |
| Opened again (served from the scope's pointer) | 1 ms |
| Answer size | 5 KB |

Per 50k chunk:

| Statement | Time |
|---|---:|
| Keys and kinds | about 620 ms |
| Value counts for the tracked keys | about 500 ms |
| Numeric bounds | 70–140 ms |
| Entity counts | 70 ms |
| Residual keys | 46 ms |

Two costs changed the design:

- Computing the four sign-split bounds on every key row made the key scan
  2–3× slower. They now run only for keys that hold numbers.
- Filtering out the 40 platform keys in Cypher (`NOT _k IN $_skip`) cost
  another 10%. They are dropped in Python instead.

## 14. Properties kept raw (P5a)

A node keeps a user property in `propertiesRaw`, as JSON text, when the
value is nested or the name is past the graph's native-name budget. Cypher
can't parse that text, so a search on such a key used to match nothing
there. Now it is exact (`falkordb_search/raw_properties.py`):

- **Which labels hold raw data.** One statement per graph and data
  version. `bench_1m` holds none, so the whole path is skipped there.
- **Per unit of those labels,** a probe reads the raw text of the nodes
  whose JSON names one of the predicate's keys (`"key":`, as `json.dumps`
  writes it). Python evaluates each condition on those values with
  `search_semantics.evaluate`, the same reference the compiled Cypher is
  tested against.
- **The answer goes into two ID lists per condition.** The condition
  becomes `(raw ∧ true) ∨ (¬raw ∧ native)`: a node keeps a key in one
  place, so this is exact inside AND, OR and NOT. A condition that no node
  of the unit keeps raw goes back to its plain form.
- **Membership** (rule chips) answers the same way, for each URN batch.
- **Free-text search** (`searchableText`) now includes string values kept
  raw. Existing nodes pick this up when rewritten, or with
  `migrate_native_properties.py --searchable-text`.
- **A nested value** compares as its JSON text.

Measured on `bench_1m`: an exact count of `gvHash > 0` (499,566 matches).
Raw data was forced on to measure the probes, because the graph has none.

| | |
|---|---:|
| Label check (whole graph, once per data version) | about 100 ms |
| No raw data | 2.0–2.2 s |
| Raw data in every label (worst case) | 2.2–3.0 s |
| Raw data in one small label | no measurable cost |
| One probe, per 50k–150k-node unit | 8–32 ms |

The counts vary by about ±0.4 s from run to run as FalkorDB's caches warm.

## 15. Relationship predicates: where a comprehension may sit

A relationship predicate ("parent is a domain", "feeds a dashboard within
three hops", "every column described") tests the entities related to each
candidate, so it compiles to a pattern comprehension evaluated per
candidate. FalkorDB 4.18 accepts a comprehension only in some places, and
in two of the others it returns wrong rows rather than an error.
`tests/integration/test_relational_shapes_live.py` pins each behaviour
below on a graph whose right answers are known: a cycle, a diamond, a
multi-parent node, duplicate names, JSON edge properties, a rollup edge.
The shapes that fail are `xfail(strict=True)`, so an engine upgrade that
changes one turns the file red.

| Shape | Result | What the compiler does |
|---|---|---|
| Comprehension in a MATCH's WHERE | "Unable to resolve filtered alias" | Never placed there |
| Comprehension in a WITH's WHERE | `_AR_EXP_UpdateEntityIdx` error | Never placed there |
| `WITH n, <stage> AS _xt0 WHERE _xt0` | Correct after range, walk, clamp and withinHops shapes | The **tail**: every relationship is a stage here, projected bare (an `ANY(_xt IN [0] …)` wrap would short-circuit only its cheap tests and costs a level to plan) |
| `ANY(_mz IN [0] WHERE …)` in a RETURN | Correct; one column per rule | Membership, unchanged |
| A related entity tested in the comprehension's projection, `[(n)<-[:C]-(_xr) WHERE … \| test(_xr)]` | Correct, nested three levels | The form for every axis and quantifier |
| A projection that is null (a comparison with a property the entity lacks) | **The element is left out of the list** | Every relative's test is `coalesce(…, false)`, or "every one" would pass an undecidable relative by |
| A nested comprehension anchored on the outer list's element variable | **Wrong rows**: the inner pattern ignores the anchor | Never used; nesting anchors on the pattern variable `_xr` |
| A nested comprehension or a pattern predicate in a comprehension's WHERE | Fails to compile | That WHERE holds only ID comparisons, `ALL(… IN relationships(p) …)` and simple tests |
| `size((_xr)<-[:C]-())` on a comprehension variable | **Wrong rows** | "Has no parent" is `size([(_xr)<-[:C]-(_xz) \| 1]) = 0` |
| A pattern predicate such as `(n)<-[:C]-()` in a projection | "Type mismatch" | Degree inside the tail is `size([(V)<-[:R]-(_xd) \| 1]) op $p` |
| Two comprehensions reusing a name | The second comes back empty | Every name carries the compiler's counter |
| Typed comparisons (`compile_comparison`) on `_xr` or on `_xe` in the edge filter | Correct | Unchanged |
| JSON text needles on `r.properties` (`"k": "v",` / `"k": "v"}`) | Correct; nested objects are a known false positive | Edge keys held in JSON |
| `count(DISTINCT _xr)` after `OPTIONAL MATCH`; a deduplicated `size(reduce(…))` | Both correct; a diamond counts once | Counts |
| "Every one" as `coalesce(reduce(_a = null, _b IN [...] \| …), false)` | Correct: null for no relatives | Instead of `ALL` over a bound list, a list function fewer |
| A variable-length step listing routes (named, or in a comprehension) | 4.18: goes no further from an entity already on the route, but may **end** on one; which routes it finds depends on the end it starts from. From 4.20: never takes a relationship twice, but may pass an entity again (x → y → x → z), from either end | Past one hop (`minHops` > 1), routes must pass no entity twice: `size(nodes(p)) = size(<p's nodes deduplicated>)`, which every engine agrees on. From one hop, the relatives are the same either way. Containment ranges (`descendant`, `ancestor`) are not held to it, containment being a tree: through a containment cycle, a range starting past one level can reach an entity a shorter route reaches — on 4.18 by ending on it, from 4.20 also by going on from it |
| A variable-length step in a MATCH with no path variable | 4.18: **reads walks**, not routes (x → y → x → y), and with alternated types past the routes' depth, neither. From 4.20: trails, as a named path does | Never emitted past one hop: the hop continuation names its path |

**Cost.** A comprehension is built for every row that reaches its
projection, even when a conjunct beside it is false. Inside
`ANY(… WHERE …)`, AND and OR short-circuit the tests, not the building of
the lists. Three rules follow:

- Cheap top-level conditions filter in the clause's WHERE (the **head**),
  so a row that fails them never pays for a traversal.
- Each top-level relationship is its own tail stage, cheapest first, so a
  row that one rejects is spared the rest.
- A related entity's simple tests (typed and text comparisons, its type,
  its URN, key names) sit in the comprehension's WHERE, which spares the
  projection for related entities that fail them.

A related entity's own conditions are compiled for its native values only.
The raw-property probe (§14) answers for the unit's own nodes, not for
their relatives.

**Planning.** FalkorDB plans a statement the first time it sees its text
and caches the plan (25 per graph), so a cost here is paid once per shape —
but per shape: the uncapped engine's statements differ per label. The time
to plan grows with how deeply list functions nest, and steeply for a large
expression: a typed number comparison (`falkordb_typed_ops`) takes 30 ms to
plan in a WHERE, 98 ms wrapped in two `ANY`s and 325 ms in four, where a
plain one stays at 1–4 ms. Inside a relationship it sits in several. So:

- the decimal-text branch of a number comparison is written out rather than
  bound in nested comprehensions (300–450 ms to plan inside a two-hop edge
  filter, 140–200 written out), the only change to that module's output;
- stages are projected bare, a relative's test is not wrapped to
  short-circuit, "every one" is a `reduce`, and a one-step relationship
  binds its edge instead of testing `ALL(… IN relationships(p))`.

A relationship's first run of a shape still costs 130–550 ms per statement
with a number comparison in its edge filter (under 50 ms without); nested
three deep, 60–140 ms. Strings, types, URNs and key names stay cheap.

## 16. Connections: edges as results

A Connections search (`kind: edges`, `falkordb_search/edges.py`) returns
edges: every direct edge from an entity meeting one condition to an entity
meeting another. One end, the anchor, is read as a search for its entities
would read it (§12's plan and units); each match expands its edges; the far
end is tested on each edge. Measured on FalkorDB 4.18.11 with
`backend/scripts/bench_search_edges.py` — a 2M-node graph from
`seed_search_bench.py` (§1) given two `DERIVES` per field, a 100,000-edge hub
and the examples' properties: 6.85M edges.

**The statement shapes.** Each was checked against a direct count first.

- **Far end.** Its plain tests sit in the edge `MATCH`'s `WHERE`. Its
  relationships are projected after it, carrying `n, e, m`, as §15's stages
  do.
- **Anchored on the target.** The arrow points the other way. Every row still
  reads source → target.
- **Either way: two passes over each unit.**
  - The second pass reads the edges stored the other way round, and leaves out
    those the first counts.
  - It tests the other end's condition on the anchor once per entity, before
    the expansion, then on the far end per edge.
  - Both are coalesced, so an unknown never drops an edge.
- **One statement per unit.** Per edge type, it returns the exact count and the
  first k rows in order. An `ORDER BY` before a grouped `collect` keeps its
  order in every group, checked on groups of 6,000 to 100,000 rows.
- **A page read back.** Each edge is found by its ends' IDs, checked by their
  URNs, then its own ID between them. That is `NodeByIdSeek` twice, then
  `Expand Into`: 500 edges of a 100,000-edge hub in 8–10 ms, whatever its
  degree.
- **One compiler for both ends** (§15). Two comprehensions sharing a pattern
  alias leave the second empty, so the anchor end, the far end, the
  either-way conditions and the scope check take their names from one counter.
- **Bands of edge IDs.** A band re-expands its nodes' edges, but divides the
  far end's tests, the sort and the collect. A unit far past its time is cut
  in both its nodes and its edges, so a hub can be cut too.

**The far end's scope.** It is `plan._in_scope`'s test, made per edge:
- a label in scope;
- on the canvas, in `visible` mode;
- below the view's roots: an upward check against their IDs, the first stage.

A view has at most 5,000 roots (`DEEP_SEARCH_SCOPE_ROOT_URNS_CAP`). On 30,666
edge rows, the check cost +3 µs a row with 64 roots and +24 µs with 5,000,
paid only by rows that passed everything else. So no view is refused for its
roots.

**Which end anchors.** Both ends read native values only, so either end gives
the same answer; `test_search_edges_live.py` holds every case to it. The
choice is cost.

- A **named end** comes first: it is read by ID, or down from its entities.
- Then an end with a **plain test beyond its types**. On 180,000 columns,
  "string, called bob → whose parent's family is smith" took 0.2 s anchored on
  the plain end and 1.1 s on the relationship end. A relationship is the
  costliest test, better paid by the edges a cheaper end reaches than by every
  entity.
- Then **types alone**, then **relationships alone**, the end of fewer entities
  breaking ties.

**At scale** (first answers waiting 1 s, units two at a time):

| Search | Edges | Complete | First answer | Direct Cypher |
|---|---:|---:|---:|---:|
| string field called bob → anything | 1,270 | 2.43 s | 1.10 s | 0.31 s |
| the hub (named) → a string field | 33,334 | 0.45 s | 0.45 s | 0.06 s |
| any dataset (the hub at the far end) → a string field | 33,334 | 3.47 s | 1.17 s | 0.51 s |
| inside a domain → a string field | 17,806 | 0.80 s | 0.80 s | 0.15 s |
| a string field → one whose parent's family is smith | 127,021 | 12.75 s | 1.29 s | 3.65 s |
| a view of 100 roots: a string field → anything | 13,005 | 2.95 s | 2.95 s | 0.72 s |
| a view of 1,000 roots: a string field → anything | 1,265,934 | 23.46 s | 1.92 s | 13.48 s |
| 5,000 entities on the canvas, between them | 9,962 | 0.59 s | 0.59 s | 37.94 s |
| the smith search, a unit's budget cut to 1 s | 127,021 | 13.10 s | 1.43 s | 3.62 s |

- Every total is exact, the same as the direct count.
- The direct statements are single-threaded and answer one count. The engine
  pages, ranks, holds 2,000 ordered edges and stays exact under any budget:
  cut to 1 s a unit (the last row, run with `DEEP_SEARCH_CHUNK_TIMEOUT_MS=1000`),
  the smith search still finished.
- The selective searches spend their time scanning the anchor's label in
  units.

## 17. The relationship property catalog

`POST /search/catalog` with `subject: "relationships"` lists the properties
of the relationships between the entities in a view's scope. The answer has
the entity catalog's shape (§13): `entities` counts relationships,
`entityTypes` and `byEntityType` are relationship types, `residual` counts
the relationships holding a key in their JSON, and there are no tags.
Rollups (`AGGREGATED`) are never read.

**Which relationships.** Those a Connections search (§16) of any
relationship (`edgeClass: "any"`) between any two entities in the scope
reads: units are bands of source entities, sized from each relationship
type's count in `db.meta.stats()`, and a hub's edges are split by edge-ID
band. It never scans `ID(r)` ranges per type, which costs O(E × N).

**Two parts per unit.** A relationship keeps a user's properties natively
within the property-name budget and the rest in its JSON bag,
`r.properties`. A relationship written before that keeps every one in the
bag. Cypher can't parse the bag, so:

- Relationships with an empty bag (`'{}'`) are counted in the graph, as
  entities are: keys and kinds as one collected row, a probe of a new key's
  first 2,000 values, values for keys under the cap, and sign-split bounds
  for numeric keys.
- Relationships holding a bag are read a page at a time in
  (source, edge) ID order and counted in Python, as every reader takes a
  relationship (`falkordb_provider.edge_user_properties`):
  - the bag wins a name held both natively and in the bag;
  - a `confidence` that isn't a number is the user's;
  - a key from the bag is also counted as `residual`.

**Drafts.** Main's answer, with the relationships the draft added, changed
or removed folded in (`draft_search._fold_relationships`):

- Each is taken out as main holds it, when both its ends are in the scope
  there, and counted back as the draft holds it.
- Main's value is read between the relationship's two ends, both seeked by
  their URN index (`relationships_between`), never by `r.id`.
- As with entities, `residual` is left as it was, and a draft past
  `DRAFT_SEARCH_MAX_DELTA` relationships shows main's answer and says so.

**Within one reply.** FalkorDB cuts a reply at `RESULTSET_SIZE` rows without
saying so. Every catalog statement, for entities and relationships, stays
inside one:

- keys and kinds come back as one collected row;
- `propertiesRaw` and the bags are read in pages;
- statements about keys ask about at most 500 keys at a time;
- the tag-set cutoff is one row inside the cap.

**Measured.** The CI step "Property catalogs at scale"
(`test_catalog_scale_live.py`, the `CATALOG_SCALE_REPORT` line) reads
999,980 relationships across eleven types. One entity is a hub with 499,990
of them. Half keep their properties natively and half in the bag. Every
count is exact.

| | |
|---|---:|
| Complete | 68.5 s, 6 requests |
| Bag pages (114 statements) | median 0.69 s, p95 1.25 s, max 1.48 s |
| Slowest statement of any kind | 1.76 s |
| The entity catalog of the same graph's 50,001 entities | 0.1 s |

No statement came near the per-unit budget, so the hub's band was read whole.
The hub split by edge-ID band (§16) is the fallback for one that does.

## 18. A search by words: why each type's full-text index isn't read

R6.6 keeps each name's words on the entity (`gxAlt`, `name_words` of its
`displayName`) and makes one full-text index per type on them, with no stemming
and no stop words (`words_index_ddl`). Asked for word starts (`led* ent*`), the
index answers in milliseconds. But on FalkorDB 4.18.3 and 4.22.6 alike it can
leave names out, and nothing in its reply says so:

- **A start reaches 94 words.** A prefix expands to at most the first 94
  distinct words below it, in code-point order, at any length: 2, 3 or 4
  letters. With 95 to 300 words below a start, it found the names of 94 of
  them. Names per word aren't limited (10 words × 30 names: all 300). R6.0's
  573,324 tables had no 3- or 4-letter start with more than 52 words, which is
  why only starts of 1 or 2 letters looked short there.
- **Words of deleted or renamed names keep their places** until FalkorDB cleans
  its word list, and count toward the 94. With 150 deleted words ahead of 50
  live ones, the index found none of the 50, still none after 40 s on 4.22.6
  (4.18.3 had cleaned them by then). Renamed ones were gone within 40 s on both.
- **A word holding a character past U+FFFF is never found**, by any start
  (Deseret, mathematical letters, CJK Extension B to G): the index reads 16-bit
  characters. Letters, digits and marks of the BMP inside a word are found.

So a search by words reads names, as a search by Contains does: its words are
tested on `gxAlt` in each statement, in the units any search uses (ranges, a
walk under a view's roots, clamped ranges). The answer and its count are exact
for starts of any length, at Contains' cost. The index stays made, and unread.

Reading it exactly needs a list of the words that exist: one node per distinct
word (22.9 MB for R6.0's 54,729 words), added before the names that use them and
never removed. The list splits a wide start into narrower ones the index answers
whole, asks the index for live words only, and says when a start is too wide to
split. `tests/integration/test_search_words_live.py` watches every statement a
search sends: none asks the index.
