# Synodic — Seed Scripts

Scripts for generating and loading synthetic enterprise data-lineage graphs into FalkorDB or Neo4j.

## Prerequisites

| Dependency | Required For | Default |
|---|---|---|
| FalkorDB | `seed_falkordb.py`, `seed_large_lineage.py` | `localhost:6379` |
| Neo4j | `seed_neo4j.py` | `bolt://localhost:7687` |
| Python 3.11+ | All scripts | — |
| Docker | `docker_seed.py`, `seed.sh --docker` | — |

Start the infrastructure first:

```bash
# Via docker-compose (recommended)
docker compose up falkordb postgres

# Or run FalkorDB standalone
docker run -p 6379:6379 -p 3000:3000 falkordb/falkordb:v4.22.6
```

---

## Quick Start

```bash
# Helper script (auto-detects venv, sets defaults)
./backend/scripts/seed.sh

# Or run directly
python backend/scripts/seed_falkordb.py --scenarios finance,ecommerce --scale 1
```

---

## Seed Scripts Overview

### `seed_falkordb.py` — Primary FalkorDB Seeder

The main seeder for development and demos. Generates a complete enterprise graph with configurable scenarios, breadth, and depth.

```bash
python backend/scripts/seed_falkordb.py [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--scenarios` | `finance` | Comma-separated list: `finance`, `hr`, `marketing`, `ecommerce`, or `all` |
| `--scale` | `1` | Volume multiplier (1 = ~1k nodes). Fills with archive data to reach target |
| `--breadth` | `1` | Parallel system chains per domain. 2 = doubled source systems |
| `--depth` | `1` | Transformation layers (staging tiers). 2+ = richer lineage paths |

**Examples:**

```bash
# Minimal demo (finance only, ~200 nodes)
python backend/scripts/seed_falkordb.py --scenarios finance

# Full demo with all 4 domains
python backend/scripts/seed_falkordb.py --scenarios all --depth 2

# Stress test (~5k nodes, deep lineage)
python backend/scripts/seed_falkordb.py --scenarios all --scale 5 --breadth 2 --depth 3
```

**What it generates:**

| Layer | Entity Types | Description |
|---|---|---|
| Governance | `Tag`, `GlossaryTerm` | PII, Certified, GDPR-Sensitive tags; business terms (Revenue, EBITDA, etc.) |
| Source | `Domain` → `DataPlatform` → `Container` → `Dataset` → `SchemaField` | SAP, NetSuite, Shopify, Workday, etc. |
| ETL | `DataFlow` → `DataJob` | Airflow pipelines with extract/validate/load steps |
| Transform | `Container` → `Dataset` → `SchemaField` (in Snowflake) | Bronze/silver/gold staging tiers with dbt transforms |
| Mart | `Dataset` (aggregated) | Rolled-up summary tables with `AGGREGATED` edges |
| Consumption | `Dashboard` → `Chart`, `Report` | Tableau dashboards, scheduled reports |
| Application | `App` | Internal portals consuming from gold datasets |

**Edge types used:**

| Edge | From → To | Purpose |
|---|---|---|
| `CONTAINS` | Parent → Child | Structural hierarchy |
| `TRANSFORMS` | SchemaField → SchemaField | Column-level lineage |
| `CONSUMES` | Dataset → DataJob | ETL input |
| `PRODUCES` | DataJob → Dataset | ETL output |
| `BELONGS_TO` | GlossaryTerm → Domain | Ownership |
| `TAGGED_WITH` | Dataset/SchemaField → Tag | Governance tagging |
| `RELATED_TO` | Dataset → Dataset | Cross-domain relationships |
| `AGGREGATED` | SchemaField → SchemaField | Roll-up lineage |

---

### `seed_large_lineage.py` — Large-Scale Lineage Seeder

Designed for performance testing with realistic multi-hop lineage across three enterprise domains (Finance/SAP, Sales/Salesforce, Marketing/eCommerce).

```bash
python backend/scripts/seed_large_lineage.py [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--scale` | `1.0` | Volume factor. `1.0` = 100k nodes, `10.0` = 1M nodes |
| `--dry-run` | off | Generate in memory only, skip database push |
| `--push-falkordb` | off | Push generated data to FalkorDB (required for actual seeding) |

**Examples:**

```bash
# Dry run — generate and count, don't push
python backend/scripts/seed_large_lineage.py --scale 0.1 --dry-run

# Push 100k nodes to FalkorDB
python backend/scripts/seed_large_lineage.py --scale 1.0 --push-falkordb

# 1M node stress test
python backend/scripts/seed_large_lineage.py --scale 10.0 --push-falkordb
```

**Key differences from `seed_falkordb.py`:**

- Fixed 3-domain layout (Finance, Sales, Marketing) with hardcoded realistic schemas (SAP VBAK/VBAP, Salesforce Account/Contact/Opportunity, etc.)
- Full medallion architecture: Source → Airflow → S3 Bronze → Spark Silver → Snowflake Gold → Mart
- Column-level lineage with proper `DataJob` intermediaries (`CONSUMES` → Job → `PRODUCES`)
- PII auto-detection on columns (email, phone, names) with `TAGGED_WITH` → PII tag
- Bulk Cypher push with label-specific `MATCH` for performance at scale
- Scale filler generates archive data to reach target node count

---

### `seed_search_bench.py` + `bench_search_engine.py` — Search Engine Benchmark

`seed_search_bench.py` writes a graph built to test property search at scale. It has:

- a `Domain → Container → Dataset → SchemaField` hierarchy, plus `TRANSFORMS` lineage;
- typed properties of every kind a search compares: int64 ids, numeric text, floats, booleans and their text, ISO dates, lists, mixed kinds, and missing keys.

`bench_search_engine.py` times the search engine's statements on that graph and prints a Markdown report. It uses the real compiler. `docs/search-engine/S0_FINDINGS.md` quotes one run.

```bash
python -m backend.scripts.seed_search_bench --nodes 1000000 --graph search_bench
python -m backend.scripts.bench_search_engine --graph search_bench --width 50000
```

| Flag | Default | Description |
|---|---|---|
| `--nodes` | `1000000` | Total nodes (seeder) |
| `--owners` | `5000` | Distinct `owner` values (seeder) |
| `--seed` | `42` | Random seed (seeder); the graph is dropped first |
| `--width` | `200000` | ID-range width per chunk (benchmark) |
| `--host` / `--port` / `--graph` | `localhost` / `6379` / `search_bench` | Target (both) |

---

### `seed_neo4j.py` — Neo4j Seeder

Same generation logic as `seed_falkordb.py` but pushes to Neo4j via the `Neo4jProvider`.

```bash
python backend/scripts/seed_neo4j.py [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--scenarios` | `finance` | Same as `seed_falkordb.py` |
| `--scale` | `1` | Same as `seed_falkordb.py` |
| `--breadth` | `1` | Same as `seed_falkordb.py` |
| `--depth` | `1` | Same as `seed_falkordb.py` |
| `--wipe` | off | Wipe all data before seeding |

**Environment variables:**

| Variable | Default | Description |
|---|---|---|
| `NEO4J_URI` | `bolt://localhost:7687` | Neo4j connection URI |
| `NEO4J_USERNAME` | `neo4j` | Auth username |
| `NEO4J_PASSWORD` | `password` | Auth password |
| `NEO4J_DATABASE` | `neo4j` | Target database |

---

### `docker_seed.py` — Docker-Aware Seeder

Wraps `seed_falkordb.py` for use as a one-shot Docker container. Waits for FalkorDB health, checks if data already exists (skips if so), then seeds.

```bash
# Standalone
python backend/scripts/docker_seed.py --scenarios all --scale 1

# Via docker-compose (recommended)
docker compose --profile seed up --build
```

**Environment variables (set in `docker-compose.yml`):**

| Variable | Default | Description |
|---|---|---|
| `FALKORDB_HOST` | `localhost` | FalkorDB hostname |
| `FALKORDB_PORT` | `6379` | FalkorDB port |
| `FALKORDB_GRAPH_NAME` | `nexus_lineage` | Target graph name |
| `SEED_SCENARIOS` | `finance,ecommerce` | Scenarios to generate |
| `SEED_SCALE` | `1` | Scale factor |
| `SEED_BREADTH` | `1` | Breadth multiplier |
| `SEED_DEPTH` | `2` | Depth multiplier |
| `SEED_FORCE` | `false` | Set `true` to re-seed even if data exists |

---

### `optimize_falkordb.py` — Index Creation

Creates FalkorDB indices on `urn`, `displayName`, and `qualifiedName` across all node labels. Run after seeding for query performance.

```bash
python backend/scripts/optimize_falkordb.py
```

---

## Shell Script: `seed.sh`

Convenience wrapper that handles venv activation, argument parsing, and backend selection.

```bash
./backend/scripts/seed.sh [OPTIONS]
```

| Flag | Description |
|---|---|
| `--all` | Seed all scenarios (finance, hr, marketing, ecommerce) |
| `--scenarios <list>` | Comma-separated scenario list |
| `--scale <n>` | Scale factor |
| `--breadth <n>` | Breadth multiplier |
| `--depth <n>` | Depth (transformation layers) |
| `--large` | Use `seed_large_lineage.py` instead of `seed_falkordb.py` |
| `--neo4j` | Use `seed_neo4j.py` (requires Neo4j running) |
| `--docker` | Run via `docker compose --profile seed` |
| `--wipe` | Wipe existing data before seeding (Neo4j) or force re-seed (Docker) |
| `--dry-run` | Generate only, don't push (large lineage mode) |

**Examples:**

```bash
# Default: finance + ecommerce, depth=2
./backend/scripts/seed.sh

# All scenarios via Docker
./backend/scripts/seed.sh --docker --all

# Large-scale performance test (100k nodes)
./backend/scripts/seed.sh --large --scale 1.0

# Neo4j with wipe
./backend/scripts/seed.sh --neo4j --all --wipe

# Dry run to check node/edge counts
./backend/scripts/seed.sh --large --dry-run --scale 0.5
```

---

## Scenarios

Each scenario generates a complete data lineage chain from source systems through transformations to consumption.

| Scenario | Domain | Source Systems | Datasets | Consumption |
|---|---|---|---|---|
| `finance` | Finance | SAP ERP, NetSuite | Sales, Accounting, Materials, Transactions | CFO Dashboard, Monthly Variance, Tax Audit |
| `hr` | Human Resources | Workday, Greenhouse | Workers, Compensation, Applications | Headcount Overview, Recruitment Funnel |
| `marketing` | Marketing | Google Ads, HubSpot | Campaigns, Keywords, Contacts, Leads | Marketing ROI, Lead Attribution |
| `ecommerce` | eCommerce | Shopify, Stripe | Orders, Products, Charges, Refunds | Sales Dashboard, Inventory Health |

---

## Entity Types

All 14 entity types from the graph model:

| Entity Type | Node Label | Description |
|---|---|---|
| `DOMAIN` | `domain` | Business domain (Finance, HR, etc.) |
| `DATA_PLATFORM` | `dataPlatform` | Infrastructure platform (Snowflake, SAP, S3) |
| `CONTAINER` | `container` | Database, schema, or bucket |
| `DATASET` | `dataset` | Table, file, or topic |
| `SCHEMA_FIELD` | `schemaField` | Column with `dataType`, `nullable` properties |
| `DATA_FLOW` | `dataFlow` | Pipeline / DAG (Airflow, dbt project) |
| `DATA_JOB` | `dataJob` | Individual ETL step within a flow |
| `DASHBOARD` | `dashboard` | BI dashboard (Tableau) |
| `CHART` | `chart` | Visualization within a dashboard |
| `REPORT` | `report` | Scheduled report with `schedule` property |
| `GLOSSARY_TERM` | `glossaryTerm` | Business term with definition |
| `TAG` | `tag` | Governance label (PII, Certified, GDPR, etc.) |
| `APP` | `app` | Internal application consuming data |
| `SYSTEM` | `system` | Processing system (Spark cluster) |

## Edge Types

All 8 edge types from the graph model:

| Edge Type | Relationship | Description |
|---|---|---|
| `CONTAINS` | Parent → Child | Structural containment hierarchy |
| `TRANSFORMS` | SchemaField → SchemaField | Column-level data lineage |
| `CONSUMES` | Dataset/Job → Job/App | Input dependency |
| `PRODUCES` | Job → Dataset/Report | Output dependency |
| `BELONGS_TO` | GlossaryTerm → Domain | Domain ownership |
| `TAGGED_WITH` | Any → Tag | Governance classification |
| `RELATED_TO` | Dataset → Dataset | Cross-domain association |
| `AGGREGATED` | SchemaField → SchemaField | Roll-up/summary lineage |

---

## Node & Edge Fields

All model fields are populated by the seed scripts:

**Node fields:**

| Field | Example | Description |
|---|---|---|
| `urn` | `urn:li:dataset:orders_a1b2c3d4` | Unique identifier |
| `entityType` | `dataset` | Entity type label |
| `displayName` | `Orders` | Human-readable name |
| `qualifiedName` | `SHOPIFY_STORE.Orders` | Fully qualified path |
| `description` | `Source table: Orders` | Free-text description |
| `properties` | `{"dataType": "string", "nullable": true}` | Arbitrary key-value metadata |
| `tags` | `["source", "pii"]` | String tag list |
| `layerAssignment` | `bronze` | Data layer (source/bronze/silver/gold/mart/consumption) |
| `sourceSystem` | `shopify` | Origin system identifier |
| `lastSyncedAt` | `2026-03-19T12:00:00Z` | Last sync timestamp |

**Edge fields:**

| Field | Example | Description |
|---|---|---|
| `id` | `transforms-urn:...-urn:...` | Unique edge identifier |
| `sourceUrn` | `urn:li:schemaField:...` | Source node URN |
| `targetUrn` | `urn:li:schemaField:...` | Target node URN |
| `edgeType` | `TRANSFORMS` | Relationship type |
| `confidence` | `0.85` | Lineage confidence score (0.0–1.0) |
| `properties` | `{"logic": "dbt Tier 0"}` | Edge metadata |

---

## After loading data directly into FalkorDB

**Every direct load must end with a source-changed signal.** Seed scripts,
import scripts, and external connectors write FalkorDB directly, bypassing the
app's write paths — so the read caches never bump their generation and the
:AGGREGATED overlay is never rebuilt. Canvases then serve stale data until a
TTL lapses (up to 15 min) and lineage rollups stay wrong indefinitely. Cache
generation and the aggregation rebuild are **signal-driven**, so the load is
not "done" until you fire the signal:

```bash
# By graph name (resolved to its data source via the management DB)
python -m backend.scripts.signal_data_changed --graph nexus_lineage

# Or by data source id
python -m backend.scripts.signal_data_changed --data-source-id ds_abc123
```

The signal is change-gated (a no-op when the graph fingerprint is unchanged)
and idempotent, so it is safe to run after every load. The change gate
compares label/type **counts**, so a re-parent or property-only change with no
count delta reads as unchanged — pass `--force` to invalidate and rebuild
regardless of the fingerprint.

External connectors that can't shell out should call the authenticated admin
API instead: `POST /api/v1/admin/data-sources/{id}/source-changed`.

---

## View library scripts

A view's **library** is its display rules and saved queries. It travels between
views as a pack file (`*.library.json`). The format, the endpoints and more
recipes are in `docs/features/search-and-rules-reference.md`. Example packs are
in `docs/examples/search-and-rules/packs/`.

### `publish_view_library.py` — Publish a pack to one view, or every view of a data source

There is no data-source-level library. Publishing to a data source lists every
view of it that you can read, and imports the pack into each one. The script
signs in with an email and password, since there are no API tokens, and echoes
the `nx_csrf` cookie as `X-CSRF-Token`. It uses only the standard library.

```bash
export SYNODIC_BASE_URL=https://lineage.example.com SYNODIC_EMAIL=you@example.com
export SYNODIC_PASSWORD=…        # or --password; prompted when neither is set; never printed

# Dry run (the default): what each view would add, skip or refuse
python -m backend.scripts.publish_view_library governance.library.json --data-source ds_abc

# Import
python -m backend.scripts.publish_view_library governance.library.json --data-source ds_abc --apply
python -m backend.scripts.publish_view_library governance.library.json --view view_abc --apply
```

| Flag | Default | Description |
|---|---|---|
| `--view` / `--data-source` | one is required | One view, or every view of the data source you can read |
| `--strategy` | `merge` | `merge` adds what a view doesn't have; `copy` adds everything; `replace` removes a view's rules and saved queries first |
| `--apply` | off | Import. Without it nothing changes |
| `--branch` | — | Write the display rules to this draft of each view |
| `--base-url` | `$SYNODIC_BASE_URL`, else `http://localhost:8000` | The API |
| `--email` / `--password` | `$SYNODIC_EMAIL` / `$SYNODIC_PASSWORD` | Who signs in |

It prints one row per view (added, skipped, refused, removed, warnings), then
every refused item and warning with its reason. The exit status is `0` when
nothing was refused, `1` when a view refused an item or answered with an HTTP
error (a view you can read but not edit answers `403`), and `2` for a bad
argument, a file that isn't a pack, or a failed sign-in.

### `export_view_library_schema.py` — The pack's JSON Schema

This script writes `backend/common/schema/view-library.v1.json` from the models
the import reads. Run it after changing `backend/common/models/view_library.py`.
`tests/test_view_library_schema.py` fails while the committed file is out of date.

```bash
python -m backend.scripts.export_view_library_schema          # rewrite the file
python -m backend.scripts.export_view_library_schema --check  # exit 1 if it is out of date
```

---

## View placement

### `placement_dry_run.py` — What the placement contract would change

Run this before you turn on **One placement rule for every view surface**
(`placementContractEnabled`, Admin → Features → Experimental). For every live
view with layers, it reports which entities would move to another layer and why.
It is read-only. It does not read the flag, and the only file it writes is the
optional `--json` report.

```bash
python -m backend.scripts.placement_dry_run                      # every live view with layers
python -m backend.scripts.placement_dry_run --view view_abc      # one view (repeatable)
python -m backend.scripts.placement_dry_run --workspace ws_abc   # the views of one workspace
python -m backend.scripts.placement_dry_run --json /tmp/placement-dry-run.json
```

| Flag | Default | Description |
|---|---|---|
| `--view` | every view | Only this view id. Repeat it for more views |
| `--workspace` | every workspace | Only the views of this workspace |
| `--json` | — | Also write the full report to this file |

**What the counts compare.** For each view, the script reads one sample of
entities: the view's explicit entries, a page of each entity type a layer or
rule claims, a page of each rule tag, and the ancestors of all of these. It
places that sample twice, over the same nodes and containment edges. The first
pass is the server's placement today (`AssignmentEngine`, given the request the
canvas sends). The second pass is the placement contract. Each change is counted
by transition, such as `inherited->rule` (a typed child now leaves its rule-placed
parent's column), `rule->none` (rule criteria now combine with AND, or the URN
glob is now case-sensitive and treats regex characters other than `*` and `?`
literally), `none->rule` (types match in any case, property rules now work,
or a URN glob holding regex characters such as `(` `)` now matches them
literally) or `explicit->rule +stale` (the entry names a layer that no longer
exists). The report also lists inert rules, stale explicit entries, and
`rejected` views, whose config the server refuses today. Counts are for the
sample, not exact. A view whose sample hit a page limit is marked `capped`.

**What canvas-only means.** Today the canvas also places some entities itself,
and it reads parts of the config differently from the server: a type claimed by
two layers, authored rule priorities, empty rules, URN patterns, property rules
and `showUnassigned` layers. Turning the flag on changes what the canvas shows
for these views, even when the server-side counts are zero. The `canvasOnly` list
names the constructs each view uses.

For the full rollout and rollback steps, see the runbook in
[`docs/services/ASSIGNMENTS.md`](../../docs/services/ASSIGNMENTS.md).

---

## Typical Workflows

### First-time setup with Docker

```bash
# Start everything including seed
docker compose --profile seed up --build

# Verify data loaded
docker exec -it synodic-falkordb-1 redis-cli GRAPH.QUERY nexus_lineage "MATCH (n) RETURN labels(n), count(n)"
```

### Local development iteration

```bash
# Start infra only
docker compose up falkordb postgres -d

# Seed with your chosen scenarios
python backend/scripts/seed_falkordb.py --scenarios finance,ecommerce --depth 2

# Optimize indices
python backend/scripts/optimize_falkordb.py

# Start backend
cd backend && uvicorn app.main:app --reload
```

### Performance testing

```bash
# Generate 100k nodes (takes ~30s to generate, ~2min to push)
python backend/scripts/seed_large_lineage.py --scale 1.0 --push-falkordb

# Generate 1M nodes (takes ~5min to generate, ~20min to push)
python backend/scripts/seed_large_lineage.py --scale 10.0 --push-falkordb
```

### Re-seeding (clearing existing data)

```bash
# FalkorDB: drop the graph first
docker exec -it synodic-falkordb-1 redis-cli GRAPH.DELETE nexus_lineage

# Then re-seed
python backend/scripts/seed_falkordb.py --scenarios all --depth 2

# Or via Docker with force flag
SEED_FORCE=true docker compose --profile seed up --build seed
```
