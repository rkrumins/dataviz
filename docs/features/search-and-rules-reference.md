# Search & Display Rules: developer reference

Everything a script, an integration or an AI agent needs to search a View,
keep searches and display rules in a View's library, and move that library
between Views: the query model, every endpoint with its permissions and errors,
the library pack format, and ready-to-run recipes.

The user guides are [Advanced Search](/guide/advanced-search),
[Finding Connections](/guide/finding-connections) and
[Display Rules](/guide/display-rules). How the search service is built — the
validate → scope → execute pipeline and its configuration — is in
[Search: Deep & Advanced](/docs/services-search).

**This page covers:**

- The **objects**: queries, saved queries, display rules, library packs
- **Signing in from a script** (an API key, or a cookie session + CSRF)
- The **query model**: predicates, operators, scope, options, responses
- Every **search endpoint** and every **view library endpoint**, with RBAC and errors
- The **library pack format**, a hand-authored pack, and its JSON Schema
- **Recipes**: curl, building a pack, dry-run → apply, publishing to every View of a data source
- What is **not supported**

---

## The objects

| Object | What it is | Where it lives | Scope |
| --- | --- | --- | --- |
| **SearchQuery** | A request: `{predicate, scope, options}` | Sent to `POST /search/advanced`; never stored | One View (`scope.viewId` is required) |
| **Predicate** | The filter tree inside a query, a saved query or a rule | — | — |
| **Saved query** | A predicate kept under a name for everyone who opens the View | Postgres `view_saved_queries` | The View (not a branch) |
| **Display rule** | A label, colour and icon on every entity a predicate matches | The View's config (`layout.referenceLayout.displayRules`), or a draft's layout overlay | The View, per branch |
| **Library pack** | A View's rules and saved queries as a file (`*.library.json`) | A file | Moves between Views |
| **"Mine" searches** | A user's recent, pinned and named searches | Browser `localStorage` (`synodic.advancedSearch.recent.v1`) | One browser — no API |
| **Recipes** | Ready-made questions in the View's own words (its types, tags, keys and layers) | Frontend code (`panel/recipes/recipes.ts`) | Every View — no API |

The same predicate model serves search, saved queries and display rules, so a
predicate that works in one works in the others (display rules have a few more
restrictions, [below](#what-a-rules-predicate-may-not-use)).

---

## Signing in from a script

A script authenticates with an **API key** or with a **cookie session** signed
in with a password. Either way it acts as you — or, with a
[service account](/guide/service-accounts)'s key, as that account. Every endpoint
on this page takes a key unless its row says otherwise.

**With an API key.** Create one under **Account → API keys** (a service
account's, on its page) — **Data: read**
on the data sources you search, **Views: read & write** on the views whose
library you change ([API Keys](/guide/api-keys)) — and send it in the
`Authorization` header. No cookies, no CSRF header:

```bash
B=http://localhost:8000
HDR=$(mktemp); printf 'Authorization: Bearer %s\n' "$API_KEY" > "$HDR"   # keeps the key off the process list
auth=(-H @"$HDR" -H 'content-type: application/json')
```

**With a password:**

1. `POST /api/v1/auth/login` with `{"email": …, "password": …}` sets the
   session cookies: `nx_access` (HttpOnly), `nx_refresh`, `nx_access_exp` and
   `nx_csrf`. Where the deployment sets `AUTH_ENVIRONMENT_ID`, each name
   carries it as a suffix (`nx_csrf_uat`).
2. Send the cookies back on every request.
3. On every `POST`, `PUT`, `PATCH` and `DELETE`, send the header
   **`X-CSRF-Token`** with the `nx_csrf` cookie's value. Without it the answer
   is `403` with `{"detail": {"error": "csrf_failed", …}}`.

A client that sends no `Origin` or `Referer` header — curl, Python — passes the
origin check. Repeated wrong passwords answer `429` with `Retry-After`. Where
password sign-in is switched off for single sign-on, login answers `403`
`local_login_disabled` for every account except system accounts.

```bash
B=http://localhost:8000
JAR=$(mktemp)
curl -sc "$JAR" -X POST "$B/api/v1/auth/login" \
  -H 'content-type: application/json' \
  -d "{\"email\":\"$SYNODIC_EMAIL\",\"password\":\"$SYNODIC_PASSWORD\"}" >/dev/null
CSRF=$(awk '/nx_csrf/{print $7}' "$JAR")
auth=(-b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json')
```

(The same pattern as [Integration Testing](/docs/integration-testing).)

---

## The query

### Shape

```json
{
  "predicate": {"kind": "group", "op": "and", "children": [
    {"kind": "entityType", "op": "in", "values": ["dataset"]},
    {"kind": "tag", "op": "hasAny", "values": ["PII"]}
  ]},
  "scope": {"viewId": "view_abc", "scopeMode": "view"},
  "options": {"results": "both", "pageSize": 100, "includeAncestorPath": true,
              "aggregations": [{"by": "entityType", "maxBuckets": 50}]}
}
```

Keys are camelCase (snake_case is accepted too); unknown keys are ignored.
`$schemaVersion` defaults to `"1"`.

> **Important:** Send a **group** at the root, as the panel does — wrap a
> single condition as `{"kind": "group", "op": "and", "children": [ … ]}`.
> Display rules are wrapped this way before they are counted or matched. A
> [Connections search](#connections-edges-as-results) is the whole query: send
> it at the root, or as the only child of that group.

### Predicates

`kind` picks the predicate. There are 19 node predicates, and `edges`, which
returns edges instead ([Connections](#connections-edges-as-results)):

| `kind` | Fields (defaults) | Limits | Matches |
| --- | --- | --- | --- |
| `text` | `value`, `target` (`any`), `match` (`substring`), `propertyKey`, `caseSensitive` (false) | value 1–512 chars | Text in a field (targets below) |
| `property` | `key`, `op` (`eq`), `value`, `valueType` (`auto`), `caseSensitive` (false), `includeMissing` (false), `valueKey` | key 1–128 chars | A typed comparison ([operators](#property-operators)) — or, with `valueKey` in place of `value`, the entity's own `valueKey` property (`eq` · `neq` · `gt` · `gte` · `lt` · `lte`; with `auto`, an order compares as numbers and equality as text) |
| `tag` | `op`: `has` · `hasAll` · `hasAny` · `notHas` (`has`), `values` | 1–32 values | Tags, exactly. `has`/`hasAny`: any of them; `hasAll`: every one; `notHas`: none |
| `hasProperty` | `key`, `negate` (false), `keyMatch`: `exact` · `prefix` · `contains` (`exact`) | key 1–128 | The property is present — by its exact name, or (`prefix`, `contains`) by part of its name, ignoring case |
| `all` | — | — | Every entity in scope (an empty group is refused; ask for everything with this) |
| `entityType` | `op`: `in` · `notIn` (`in`), `values` | 1–32 values | The entity's type |
| `descendantOf` | `urns`, `refs`, `maxDepth` | 1–64 urns or [references](#names-instead-of-urns); depth 1–20 | Inside those containers, or one of them. In the top-level AND it bounds the search; under `or` or `not`, or in a relationship's or a Connections end's condition, it tests each entity, `maxDepth` (else the scope's `maxDepth`) deep |
| `withinHops` | `urns`, `refs`, `hops`, `direction`: `out` · `in` · `both` (`both`), `edgeClass` (`lineage`), `edgeTypes`, `edgePredicate` | 1–64 urns or references; hops 1–10 | Within N hops of those entities |
| `path` | each end named (`sourceUrns` / `sourceRefs`, `targetUrns` / `targetRefs`) or a condition (`sourceWhere`, `targetWhere`); `direction`: `outgoing` · `incoming` · `any` (`outgoing`), `edgeClass` (`lineage`), `edgeTypes`, `maxHops` (4), `maxPaths` (32), `edgePredicate` | 1–8 urns or references an end; hops 1–6 — 4 with an end a condition, 3 with both; paths 1–128 | Routes between them (`results: "paths"`): [path patterns](#path-patterns) |
| `is` | `refs` | 1–64 references | The entities those [references](#names-instead-of-urns) name |
| `related` | `axis`, `where`, `quantifier` (`any`), `count`, `minHops` (1), `maxHops`, `edgeClass`, `edgeTypes`, `edge` | [Relationships](#relationships) | Entities whose relatives meet a condition |
| `degree` | `direction`: `in` · `out` · `both` (`both`), `op`: `eq` · `neq` · `gt` · `gte` · `lt` · `lte` (`eq`), `value`, `edgeClass` (`lineage`), `edgeTypes` | value 0–1,000,000; 1–32 edge types | The number of edges |
| `isOrphan` | `edgeClass` (`lineage`), `edgeTypes` | | No edges of the class (degree both = 0) |
| `isRoot` | same | | No incoming edges (in = 0) — "no upstream" |
| `isLeaf` | same | | No outgoing edges (out = 0) — "no downstream" |
| `hasIncoming` | same | | At least one incoming edge |
| `hasOutgoing` | same | | At least one outgoing edge |
| `layer` | `layerAssignment` | a View's hand placements: 1,000 | In that layer of the View, as the shared placement rule places entities there (`docs/services/ASSIGNMENTS.md`) — `layerAssignment` names it by id, or by name ignoring case (a name two layers share is refused with their ids); a value no layer has matches the stored `layerAssignment` stamp, and says so |
| `group` | `op`: `and` · `or` · `not` (`and`), `children` | 1–128 children (service caps below) | A boolean combination |

`edgeClass` is `lineage`, `containment`, `links` (every edge type but the
hierarchy's) or `any` (every edge type the data source has); it resolves to
edge types from the data source's ontology. `edgeTypes` names types explicitly
instead, in any case — each is read as the graph spells it, and a type the data
source doesn't have is refused, naming the nearest it does.

An edge filter tests every edge walked — `edgePredicate` on `withinHops` and
`path`, `edge` on a lineage relationship — with 3 edge predicates:

| `kind` | Fields |
| --- | --- |
| `edgeProperty` | `key`, `op`, `value`, `valueType`, `caseSensitive`, `includeMissing` — as `property` |
| `edgeHasProperty` | `key`, `negate` |
| `edgeGroup` | `op`: `and` · `or` · `not`, `children` (1–32) |

An edge filter nests groups at most 3 deep and holds at most 16 conditions.

**Where an edge keeps a property.** An edge keeps the platform's own fields
natively — `id`, `confidence`, `gvHash`, and a rollup's `aggKey`, `weight`,
`sourceEdgeTypes`, `sourceLevel`, `targetLevel`, `sourceDepth`, `targetDepth`,
`levelDigest`, `gvSeq`, `latestUpdate` — and a user's properties as an item's
are: natively within the graph's property-name budget, which items and
relationships share, and the rest in one JSON text
([ADR-026](/docs/decisions#adr-026-property-storage-in-a-postgresql-side-index)).
A relationship written before edges were stored natively keeps all of its
properties in the JSON until it is written again. Every operator reads a native
value. Presence (`edgeHasProperty`, `isSet`, `isNotSet`) and equality (`eq`,
`neq`, `in`, `notIn`) read the JSON as well, comparing the value as JSON writes
it: `true` is not `1`, `5` equals `5.0`, and text ignores case unless
`caseSensitive`. Any other operator matches only a native value.
`GET /search/discover` lists each edge type's keys and where each is kept
(`edges[].storedAs`: `native` or `json`), and the search builder offers only
presence and equality for a key kept in the JSON.

### Names instead of URNs

Wherever a predicate names entities — `descendantOf`, `withinHops`, a `path`
end, `is` — it can name them by their **path of display names** instead of
their URN. A name path means the same thing in every environment, so a saved
query, rule or library pack that uses one keeps working after it moves.

```json
{"kind": "descendantOf", "urns": [], "refs": [{"path": ["Country", "United Kingdom"]}]}
```

A reference (`NodeRef`) is either `{"urn": "…"}` or:

| Field | Default | Meaning |
| --- | --- | --- |
| `path` | — | 1–12 display names, each 1–256 characters. The first is a top-level entity of the data source (inside no other); each next one is a child of the one before |
| `entityType` | — | The last name must be an entity of this type |
| `caseSensitive` | `true` | `false` compares names ignoring case (not with `**`) |

`"**"` stands for any number of levels, none included: `["Country", "**",
"London"]` is any London under Country. A path that starts with `"**"` starts
anywhere in the search's scope, so a name unique in the View (or in the layer a
search is scoped to) is enough: `["**", "orders"]`. `"**"` never ends a path or
appears twice in a row.

A path that names several entities names all of them; more than 64 is a `400`.
A path that names nothing matches nothing — it never widens a search. The
answer says what each reference named, in `scopeDiagnostics.resolvedRefs`:
`[{at, ref, count, ambiguous, samples}]`, where `at` is where it sits
(`$.children[0].refs[1]`). `POST /search/resolve` asks the same question
without searching (below). Names resolve against the published graph; exact
names are looked up through the display-name index.

### Relationships

A relationship matches an entity by the entities related to it:

```json
{"kind": "related", "axis": "parent",
 "where": {"kind": "entityType", "op": "in", "values": ["domain"]}}
```

| `axis` | The relatives | Hops |
| --- | --- | --- |
| `parent` · `child` | The container one level up · what it contains directly | one step |
| `ancestor` · `descendant` | Any container above it · anything inside it | `minHops`–`maxHops` levels; default 1–20 |
| `root` | Its top-level container — none for an entity that is top-level itself | none |
| `upstream` | What feeds it, through lineage — or, with `edgeClass: links` or `edgeTypes`, what links to it | `minHops`–`maxHops`; default 1 |
| `downstream` | What it feeds — or what it links to | as `upstream` |
| `neighbor` | Either way | as `upstream` |

The link axes are named for what the relative is, never in or out: an entity's
`upstream` relatives are its sources. (`withinHops` names the direction of the
walk instead.) The Form calls them **Is fed by**, **Feeds** and **Is linked
to**; Code mode `fedBy`, `feeds` and `linkedTo` — `incoming`, `outgoing` and
`linkedTo` over any link or named edge types.

| Field | Default | Meaning |
| --- | --- | --- |
| `where` | — | The condition a relative must meet: any predicate, relationships included, so conditions chain. Without one, any relative will do |
| `quantifier` | `any` | `any` relative meets it · `none` does · `all` do, and there is at least one |
| `count` | — | `{op, value}` in place of the quantifier: how many distinct relatives meet it, compared with `op` (`eq` · `neq` · `gt` · `gte` · `lt` · `lte`, default `gte`) to `value` (0–1,000,000) |
| `minHops` · `maxHops` | 1 · see above | 1–20; a link axis goes at most 10 |
| `edgeClass` | `lineage` | Links only: `lineage`, or `links` — every edge type but the hierarchy's, rollups aside. Not with `edgeTypes` |
| `edgeTypes` | every lineage type but rollups | Links only, any edge type but a containment one. A rollup type (`AGGREGATED`) is followed one hop only |
| `edge` | — | Links only: every edge walked meets this [edge filter](#predicates) |

What they mean, for an entity *n* whose relatives along the axis are *R(n)*:

| Construct | Matches *n* when |
| --- | --- |
| `quantifier: any` | some relative in *R(n)* meets `where` |
| `quantifier: none` | no relative does — including when *n* has none |
| `quantifier: all` | *n* has relatives and every one meets `where` |
| `count` | the number of distinct relatives meeting `where` compares as asked; `{"op": "eq", "value": 0}` matches *n* with none |
| hops | a relative is reached by a route of `minHops` to `maxHops` steps that passes no entity twice |
| — | *n* is never its own relative, a cycle notwithstanding |

**Fast when the far end is named.** A relationship in the top-level AND whose
`where` is just an `is` — "under *Country / United Kingdom*", "fed by
*Sales / orders*" — is walked **from** those entities, so it costs about what
`descendantOf` or `withinHops` does, and lineage may go up to 10 hops. A
lineage relationship's `where` may also name them as what's inside one
(`descendantOf`), one's parent or children, its ancestors or descendants (a
`parent`, `child`, `ancestor` or `descendant` relationship whose `where` is an
`is`), or an `or` of those: the walk starts from all of them. Any other
relationship is tested from each candidate — after the rest of the query
has narrowed them — and lineage goes at most 3 hops
(`DEEP_SEARCH_RELATION_MAX_HOPS`), with one exception: one relationship a query,
in the top-level AND and asking for at least one relative, may follow lineage
up to 10 hops to a far end that is a condition — "fed, within six hops, by an
uncertified dataset". It is **traced from its far end**: what its condition
matches is found across the data source, and one walk runs out from there. It
is refused past 200,000 such matches or 500,000 entities reached, and it runs
for a search that lists its matches, not for group counts. The related
entities may sit anywhere in the data source; the matches are always inside
the View.

**Fast when the query names its matches.** The same in the top-level AND —
`descendant(@"X")` (X's ancestors), `child(@"X")` (its parent),
`inside @"X" OR descendant(@"X")` — is where the search starts: those entities
are found from *X*, up or down the hierarchy, and only they are tested by the
rest of the query, rather than every entity in the scope. A Connections end
that names its entities so is the end the search starts from.

Code mode writes them as words — `parent(type:domain)`, `every
child(description IS NOT EMPTY)`, `count(child(type:column)) > 100`,
`feeds*..3(type:dashboard).via(confidence >= 0.8)`,
`outgoing[PRODUCES](type:dataset)`, `linkedTo(type:glossaryTerm)`,
`@"Country/United Kingdom"`, `inside @"Country/**/London"`; see
[Code mode](/guide/advanced-search#code-mode). An edge type named like a class
(`LINEAGE`, `LINKS`, `ANY`, `CONTAINMENT`) is quoted there,
`outgoing["LINEAGE"](…)`; bare, the word names the class.

### Path patterns

Either end of a `path` may be a condition instead of named entities: "every
route from a topic to a dataset through edges in stream mode".

```json
{"kind": "path",
 "sourceWhere": {"kind": "entityType", "op": "in", "values": ["topic"]},
 "targetWhere": {"kind": "entityType", "op": "in", "values": ["dataset"]},
 "edgePredicate": {"kind": "edgeProperty", "key": "mode", "op": "eq", "value": "stream"},
 "maxHops": 3}
```

An end is named (`…Urns` or `…Refs`) or a condition (`…Where`), not both. With
both ends conditions, routes start from entities in the search's scope. A route
passes no entity twice. Each end's condition follows a relationship's rules
(it nests one relationship deep). At most `maxPaths` routes come back, with
`truncated` when there were more — for complete, counted sets of sources or
targets, use a [relationship](#relationships).

### Connections: edges as results

`edges` asks for edges, not entities: every direct edge whose source meets
`sourceWhere` (From) and whose target meets `targetWhere` (To). "Every edge from
a string column called bob to anything whose parent's family is smith":

```json
{"predicate": {"kind": "edges",
   "sourceWhere": {"kind": "group", "op": "and", "children": [
     {"kind": "property", "key": "dataType", "op": "eq", "value": "string"},
     {"kind": "property", "key": "first_name", "op": "eq", "value": "bob"}]},
   "targetWhere": {"kind": "related", "axis": "parent", "where":
     {"kind": "property", "key": "family", "op": "eq", "value": "smith"}}},
 "scope": {"viewId": "view_abc", "scopeMode": "view"},
 "options": {"pageSize": 100}}
```

| Field | Default | Meaning |
| --- | --- | --- |
| `sourceWhere` · `targetWhere` | any entity | Each end's condition: any node predicate but `withinHops` and `path`. "Inside a container" (`descendantOf`) is allowed anywhere in it |
| `direction` | `outgoing` | `outgoing`: edges stored From → To. `either`: stored either way, each edge once |
| `edgeClass` | links | `lineage`, `containment`, `links` (every edge but the hierarchy's) or `any` |
| `edgeTypes` | — | Named edge types instead of a class (1–32); a containment type may be named |
| `edgePredicate` | — | An [edge filter](#predicates) every returned edge meets |

More examples:

```json
{"kind": "edges", "sourceWhere": {"kind": "descendantOf", "refs": [{"path": ["Finance", "orders"]}], "maxDepth": 1},
 "targetWhere": {"kind": "layer", "layerAssignment": "Sales"}}
```
— from a table, or any of its columns, into the Sales layer.

```json
{"kind": "edges", "targetWhere": {"kind": "related", "axis": "child",
   "where": {"kind": "is", "refs": [{"urn": "urn:col:42"}]}},
 "edgeTypes": ["FEEDS"], "direction": "either"}
```
— every `FEEDS` edge, either way, touching the parent of a column.

```json
{"kind": "edges", "targetWhere": {"kind": "is", "refs": [{"path": ["**", "rpt_daily_revenue"]}]}}
```
— every edge into one entity: on the demo platform graph, 5 (4 `CONSUMES`, 1
`PRODUCES`). Leave `sourceWhere` out for any source.

```json
{"kind": "edges", "targetWhere": {"kind": "related", "axis": "ancestor", "minHops": 2, "maxHops": 2,
   "where": {"kind": "is", "refs": [{"path": ["**", "Snowflake"]}]}}}
```
— every edge into anything whose grandparent is `Snowflake`: 33 on the demo
graph, as `parent` within `parent` finds.

```json
{"kind": "edges", "edgeTypes": ["TRANSFORMS"],
 "sourceWhere": {"kind": "related", "axis": "parent", "where": {"kind": "is", "refs": [{"path": ["**", "fact_orders"]}]}},
 "targetWhere": {"kind": "related", "axis": "parent", "where": {"kind": "is", "refs": [{"path": ["**", "rpt_daily_revenue"]}]}}}
```
— column lineage between two tables: 6 on the demo graph.

**In Code mode.** The panel's Code mode writes a Connections search as words,
and a library pack or saved search may hold either form:

| Code | JSON |
| --- | --- |
| `from(type:dataJob) to(type:dataset)` | `{"kind": "edges", "sourceWhere": {"kind": "entityType", "op": "in", "values": ["dataJob"]}, "targetWhere": {"kind": "entityType", "op": "in", "values": ["dataset"]}}` |
| `from(…) to[PRODUCES, CONSUMES](…)` | Adds `"edgeTypes": ["PRODUCES", "CONSUMES"]` |
| `from(…) to[lineage](…)` | Adds `"edgeClass": "lineage"`; `[containment]` and `[any]` likewise. `[links]` is the default, left out |
| `from(…) linkedTo(…)` | Adds `"direction": "either"` |
| `from(…) to(…).via(confidence >= 0.8)` | Adds `"edgePredicate": {"kind": "edgeProperty", "key": "confidence", "op": "gte", "value": 0.8}` |
| `from() to(layer:Gold)` | No `sourceWhere`: any entity. `{"kind": "edges", "targetWhere": {"kind": "layer", "layerAssignment": "Gold"}}` |

Inside an end, Code mode writes the hierarchy as words:

| In an end | JSON |
| --- | --- |
| `@"**/rpt_daily_revenue"` | `{"kind": "is", "refs": [{"path": ["**", "rpt_daily_revenue"]}]}` |
| `inside @"**/rpt_daily_revenue"` | `{"kind": "descendantOf", "refs": [{"path": ["**", "rpt_daily_revenue"]}]}`: the entity and everything below it |
| `inside @"**/fact_orders" OR descendant(@"**/fact_orders")` | `{"kind": "group", "op": "or", "children": [{"kind": "descendantOf", "refs": […]}, {"kind": "related", "axis": "descendant", "where": {"kind": "is", "refs": […]}}]}`: its family — the entity, everything below it and every container above it |
| `parent(…)` · `child(…)` | `{"kind": "related", "axis": "parent", "where": …}`; `"axis": "child"` likewise |
| `ancestor*2(…)` · `ancestor(…)` · `descendant(…)` | `"axis": "ancestor", "minHops": 2, "maxHops": 2`; no hops for any depth, 1–20; `"axis": "descendant"` likewise |
| `every child(…)` · `no child(…)` | Adds `"quantifier": "all"` · `"quantifier": "none"` |
| `count(child(…)) >= 6` | Adds `"count": {"op": "gte", "value": 6}` |

**What it returns.** `options.results` is `edges` (left out, it is filled in;
another value is a `400`). The page lists `edges` in order: the source's name,
the target's name, the edge type, then the URNs. Each edge has:
- `key`, unique in the answer;
- `id`, the canvas's id for it: its own `id`, else `source|TYPE|target`;
- `edgeType` and its `properties` — the JSON-kept ones parsed, beside the
  platform's own fields;
- `source` and `target`, each `{urn, displayName, entityType, parent,
  ancestorPath}`, the path root first, as a hit's.

`edgeTypeCounts` gives the matches per edge type, exact once the search is
complete; `totalCount` gives all of them. Pages hold at most 500 edges, and
`cursor` and `waitMs` work as for entities.

The answer to "every edge from `fact_orders`, or anything inside it, to the
Reporting layer" on the demo platform graph, cut to its first edge:

```json
{"status": "complete", "totalCount": 8, "edgeTypeCounts": {"TRANSFORMS": 8},
 "edges": [
  {"key": "704", "id": "e-00000647", "edgeType": "TRANSFORMS",
   "properties": {"logic": "COUNT(DISTINCT)", "id": "e-00000647", "confidence": 1},
   "source": {"urn": "urn:li:schemaField:customer_key_000005db", "displayName": "customer_key",
              "entityType": "schemaField",
              "parent": {"urn": "urn:li:dataset:fact_orders_000005d4", "displayName": "fact_orders",
                         "entityType": "dataset"},
              "ancestorPath": [
                {"urn": "urn:li:domain:enterprise_data_platform_00000001",
                 "displayName": "Enterprise Data Platform", "entityType": "domain"},
                {"urn": "urn:li:dataPlatform:snowflake_0000000f", "displayName": "Snowflake",
                 "entityType": "dataPlatform"},
                {"urn": "urn:li:container:analytics_gold_0000057b", "displayName": "ANALYTICS.GOLD",
                 "entityType": "container"},
                {"urn": "urn:li:dataset:fact_orders_000005d4", "displayName": "fact_orders",
                 "entityType": "dataset"}]},
   "target": {"urn": "urn:li:schemaField:unique_customers_00000645", "displayName": "unique_customers",
              "entityType": "schemaField",
              "parent": {"urn": "urn:li:dataset:rpt_daily_revenue_00000631",
                         "displayName": "rpt_daily_revenue", "entityType": "dataset"},
              "ancestorPath": [
                {"urn": "urn:li:domain:enterprise_data_platform_00000001",
                 "displayName": "Enterprise Data Platform", "entityType": "domain"},
                {"urn": "urn:li:dataPlatform:snowflake_0000000f", "displayName": "Snowflake",
                 "entityType": "dataPlatform"},
                {"urn": "urn:li:container:analytics_reporting_00000628",
                 "displayName": "ANALYTICS.REPORTING", "entityType": "container"},
                {"urn": "urn:li:dataset:rpt_daily_revenue_00000631",
                 "displayName": "rpt_daily_revenue", "entityType": "dataset"}]}}]}
```

**The rules:**
- It is the whole query. It can't sit beside other conditions, under a `not`,
  or inside another condition. It is a display rule only as a rule that
  applies to relationships ([`target`](#the-rule)).
- Both ends must be in the search's scope.
- Both ends read native property values only, as a relationship's condition
  does.
- `outgoing` follows each edge the way it is stored. On the demo graph,
  `CONSUMES` is stored from the reader to what it reads, so a chart's
  `CONSUMES` edge counts as coming into the dataset it reads; name `edgeTypes`
  to keep only the kinds that carry data in.
- Rollups (`AGGREGATED`) are never returned, and can't be named: they summarise
  other edges. Naming one is a `422`: *AGGREGATED edges are rollups of other
  edges — ask for the edges themselves*. To roll edges up to tables,
  containers or layers, group them by an entry of each end's `ancestorPath`;
  the canvas places its lit lines the same way.
- An end's relationships nest at most 3 deep (`DEEP_SEARCH_MAX_RELATION_DEPTH`),
  and its containment axes go 1–20 levels.
- `aggregations` and `sort` are refused: the order is fixed.
- An end's relationship follows lineage at most 3 hops.
- Explain shows the search as one statement, ready to edit and run.
- Counts take a Connections search as an item, counting its edges.
- Exports write each edge's fixed columns: `edgeKey`, `edgeId`, `edgeType`, then
  each end's urn, name, type, parent's urn and name, then `properties` as JSON.
  Chosen `columns` add the edge's own keys after them.
- Share links refuse it (`403`).
- It runs on the uncapped engine only: with `DEEP_SEARCH_ENGINE=legacy` it is
  a `400`.

**Text targets**: `name` (display name or qualified name), `qualifiedName`,
`description`, `tags`, `property` (with `propertyKey`), `any` (the entity's
searchable text, name and qualified name). **Match modes**: `substring`,
`prefix`, `suffix`, `exact`, and `fulltext`, a search by words (below).
`regex` is part of the model but refused (`400`).

**A search by words** (`match: "fulltext"`): every word of the value starts a
word of the entity's own display name, whatever its case. Words are split at
spaces, punctuation, `snake_case`, `camelCase` and digits, so `"ledg ent"` finds
`ledger_entries` and `LedgerEntries`, and `"edger"` finds neither. A value with
no words matches nothing.

- Target `name` only, and never `caseSensitive`.
- Answered in a search's own results, its count, facets and export, and its
  statement (`/search/explain`), on the uncapped engine. A rule, a rule's
  counts, a Connections search, a path and `DEEP_SEARCH_ENGINE=legacy` refuse
  it (`400`), so a draft's Review counts what the draft changed as main's
  (`inexact`).
- It reads the words the board's helpers keep of each name (`gxAlt`), tested
  in each statement as a search by Contains reads names, so its answer and its
  count are exact, however short a word. Each type's full-text index on those
  words is made but not read yet: it can leave names out without saying so
  (`docs/search-engine/S0_FINDINGS.md` §18). It costs what a search by
  Contains costs.
- On a graph whose helpers aren't trusted (not yet backfilled, a customer's
  graph, or `GRAPH_HELPERS_READS=0`), each word matches anywhere in the name
  instead, and a note says so.
- By relevance: the name with exactly those words first, then one that begins
  with them, then one with each as a whole word, then one where each starts a
  word.

### Property operators

19 operators. What each one takes and compares as is defined once in
`backend/common/search_semantics.py` and exported to
`backend/common/schema/searchoperators.v1.json`.

| `op` | `value` | Compares as | Notes |
| --- | --- | --- | --- |
| `eq` · `neq` | one value | string, number, boolean, date | `neq` is negative |
| `gt` · `gte` · `lt` · `lte` | one value | number, date, string | |
| `between` | `[low, high]` | number, date, string | Both ends included; swapped if reversed |
| `in` · `notIn` | a list | string, number, boolean | "is one of" / "is none of"; `notIn` is negative |
| `containsAll` | a list | string, number, boolean | A list property holding every value |
| `contains` · `notContains` · `startsWith` · `endsWith` | one value | string | `notContains` is negative |
| `withinLast` | an ISO-8601 duration: `P30D`, `P2W`, `P6M`, `P1Y`, `PT12H` | date | Relative to now; a time part compares to the second, else to the day |
| `isSet` · `isNotSet` | none | — | The key is present / absent |
| `isEmpty` · `isNotEmpty` | none | — | Missing, blank text or an empty list / anything else |

**`valueType`**: `auto` (default), `string`, `number`, `boolean`, `date`.
Under `number` a stored `"15"` is 15; under `string` a stored 15 is `"15"`.
`auto` compares booleans as booleans, numbers as numbers, and lets ordering
operators read numeric or ISO text as a number or date. Send an integer above
2^53 as its digits in a string with `valueType: "number"` — it is compared
exactly. Dates compare at the grain you give (`2026-05-01` compares days).

**Lists** match when any element does (a negative operator: when none does).
**Missing keys**: a negative operator (`neq`, `notIn`, `notContains`) leaves out
entities without the key unless `includeMissing` is true, whereas a `not` group
includes them — `not(owner = "alice")` matches entities with no owner, `owner
neq "alice"` does not. A value that can't be compared as asked is a `400` in
plain words ("between needs a lower and an upper value", "give a duration like
P30D").

### Tree rules and limits

| Rule | Default | Setting |
| --- | --- | --- |
| Depth (each group and leaf is a level) | 6 | `DEEP_SEARCH_MAX_TREE_DEPTH` |
| Leaves in the whole tree | 64 | `DEEP_SEARCH_MAX_LEAF_COUNT` |
| Children of one `or` group | 24 | `DEEP_SEARCH_MAX_OR_BRANCH` |
| A `not` group | exactly one child | — |
| `withinHops`, `path` | only in the top-level AND (never under `or` / `not`, nor in a relationship's or path end's condition); one `path` per query | — |
| Relationships inside relationships (and path ends) | 3 deep | `DEEP_SEARCH_MAX_RELATION_DEPTH` |
| Lineage hops a relationship tests from each candidate | 3 (at most 6) | `DEEP_SEARCH_RELATION_MAX_HOPS` |
| Lineage hops when the far end is named (an `is`, in the top-level AND) | 10 | — |
| Lineage hops traced from a far end that is a condition (at least one relative, in the top-level AND; one a query) | 10, from at most 200,000 matches reaching at most 500,000 entities | — |
| Entities one reference names | 64 | — |
| A `layer` filter: entities its View places by hand | 1,000 | — |
| A `layer` filter: its View's layer rules | as many as FalkorDB parses in a quarter of its budget — types merge into one list, a property comparison costs most (some thirty) | — |
| A query of only `text` with `target: "any"` | refused on a View that bounds neither its roots nor its entity types | — |

A relationship's condition counts toward depth and leaves like any other
part of the tree. Breaking a rule is a `400` naming where (`$.children[2]`,
`$.children[1].where`).

### Scope

| Field | Default | Notes |
| --- | --- | --- |
| `viewId` | **required** | Every search is bound to a View |
| `scopeMode` | `view` | `view`: the View's roots and everything below them. `visible`: only `visibleUrns`. `data_source`: the whole data source, past the View's boundary |
| `visibleUrns` | — | Up to 20,000; required for `visible` |
| `rootUrns` | — | Narrow to these containers. Up to 5,000 (`DEEP_SEARCH_SCOPE_ROOT_URNS_CAP`). URNs outside the View are dropped (`X-Search-Dropped-URNs`); when all are, the answer is empty |
| `maxDepth` | 12 | 1–64. Never deeper than the View's own, nor than 20 — except on a Graph view, where a depth the request asks for holds, up to 64 (the Graph board drills as deep as the data goes) |
| `entityTypes` | — | Up to 512, each one the View shows (else `400`) |
| `layerAssignment` | — | Accepted, not applied |

The server resolves the View's boundary itself and never takes it from the
request. The View must belong to the data source being searched, or the answer
is `400` "This view belongs to a different data source than the one being
searched."

### Options

| Field | Default | Range / values |
| --- | --- | --- |
| `results` | `aggregates` | `aggregates` · `hits` · `both` · `paths` · `edges`. **The default returns no hits** — set `hits` or `both`. A [Connections search](#connections-edges-as-results) answers `edges`, filled in when left out |
| `aggregations` | — | A list of facets (below) |
| `pageSize` | 50 | 1–5,000; a Connections search's pages hold at most 500 |
| `cursor` | — | From the previous page |
| `sort` | `relevance` | `relevance` · `displayName` · `qualifiedName` · `depth` · `matchCount` |
| `sortProperty` | — | Order by this property instead |
| `sortDir` | `desc` | `asc` · `desc` |
| `includeAncestorPath` | false | Each hit's containers, root first |
| `highlights` | true | Where the text matched |
| `softDeadlineMs` | 60,000 | 200–120,000. On expiry: what was found, with `deadlineExceeded: true` |
| `candidateCap` | 10,000 (`DEEP_SEARCH_CANDIDATE_CAP`) | 100–100,000. Bounds aggregate-only searches and facets; hits are never capped |
| `waitMs` | — | 0–120,000. Progressive: answer after this long with `status: "running"` |
| `sessionId` | — | Continue a running search |

**Aggregations** (`AggregationSpec`): `by` is `ancestorType` (needs
`ancestorEntityTypes`, up to 16), `ancestorLevel` (needs `ancestorLevel`,
0–20), `ancestor` (every container, with `typeCounts`), `parent`, `tag`,
`entityType` or `property` (needs `propertyKey`); `maxBuckets` 1–20,000
(default 50); `sampleHitsPerBucket` 0–20 (default 3). `subAggregation` is
refused (`400`).

**Which engine runs it.** With the default `DEEP_SEARCH_ENGINE=v2`, a search
that returns hits (`hits` or `both`, no `path`) runs on the uncapped engine:
every match is found and counted exactly, however many, and `candidateCap`
applies only to facets. A Connections search does too. `aggregates` and
`paths` run on the capped engine.

**Paging and progress.** Repeat the same query with `options.cursor` set to the
last answer's `cursor` for the next page. With `waitMs` (the panel sends 800),
the first answer comes early with `status: "running"` and `progress`; repeat
the same query with `options.sessionId` until `status` is `complete`. One
request runs for at most about 100 s on the server; a longer scan answers with
what it has and a `sessionId` to continue from.

### The response

`SearchResultPage`:

| Field | Meaning |
| --- | --- |
| `hits` | `[{node, score, matchedPredicates, highlights, ancestorPath}]` in the **server's order** — don't re-sort by `score` |
| `aggregates` | One bucket list per requested aggregation: `{ancestorUrn, ancestorDisplayName, ancestorEntityType, ancestorDepthFromScopeRoot, matchCount, typeCounts, sampleHits}` |
| `paths` | `[{nodes: [{urn, displayName, entityType}], edges: [{sourceUrn, targetUrn, edgeType, properties}], hopCount}]` |
| `edges` | A Connections search's page: `[{key, id, edgeType, properties, source, target}]`, each end `{urn, displayName, entityType, parent, ancestorPath}` |
| `edgeTypeCounts` | A Connections search's matches per edge type — exact once `complete` |
| `cursor` | The next page, when there is one |
| `totalCount` | Exact matches in scope; `null` while unknown |
| `candidateCount` · `countStatus` | Matches found; `exact` or `lowerBound` |
| `status` · `progress` · `sessionId` | `running` / `complete`, `{scanned, total, matched}`, the session to continue |
| `truncated` · `deadlineExceeded` | The answer stopped short |
| `elapsedMs` · `cacheHit` · `dataVersion` · `stale` | Timing, and which graph data it read (`stale`: the data changed since the session began) |
| `scopeDiagnostics` | What the server applied: `effectiveRootUrns`, `effectiveMaxDepth`, `effectiveEntityTypes`, `droppedRootUrns`, `lineageEdgeTypes`, `containmentEdgeTypes`, `notes`, and what each name reference named (`resolvedRefs`) |

Headers: `X-Search-Scope-Hash`, and `X-Search-Dropped-URNs` when root URNs
were dropped. A search on a draft reads the published graph and says so in
`scopeDiagnostics.notes`.

---

## Search endpoints

All under `/api/v1/{ws_id}/graph`. Every route needs a signed-in user with
`workspace:datasource:read` in the workspace, **or** a `?viewId=` the user can
read (a share link — pinned to that View's data source, `view` scope only).
Optional query parameters on each: `dataSourceId` (default: the workspace's
primary data source; one outside the workspace is `404`) and `branchId`.

| Method · path | Body → answer | Notes |
| --- | --- | --- |
| `POST /search/advanced` | `SearchQuery` → `SearchResultPage` | The search |
| `POST /search/explain` | `SearchQuery` → `{cypher, hits_cypher, inlinedCypher, params, candidate_cap, hoisted_root_urns, effective_root_urns, notes, resolvedScope}` | Compiles without running. `inlinedCypher` is the statement with its values written in, or `null` when a value has no Cypher literal. A Connections search answers `{cypher, hits_cypher, params, notes, anchor, edge_types}`: the whole scope in one statement (two joined by `UNION ALL` either way) |
| `GET /search/schema` | → the `SearchQuery` JSON Schema | `ETag`, `X-Schema-Version`; cached 5 min |
| `GET /search/discover?samplePerLabel=` | → `{labels, tagValues, edges, blobOnlyLabels, missingContainment, missingSearchableText, elapsedMs}` | Samples 1–2,000 (default 200) nodes per type; `edges[].storedAs` says where each edge key is kept. Not for share links |
| `POST /search/resolve` | `{scope, refs}` → `{results: [{count, matches: [{urn, displayName, entityType, ancestorPath}], error}], dataVersion, elapsedMs}` | What each of up to 32 [name references](#names-instead-of-urns) names in the View — how many, the first 10 with their containers. What the name picker checks as a path is typed |
| `GET /search/values?viewId=&key=&q=&limit=` | → `{key, values: [{value, count}], complete, truncated, elapsedMs}` | A property's most common values in the View; `limit` 1–50 (25); about 1.5 s. Not for share links |
| `POST /search/membership` | `{scope, items: [{id, predicate}], urns, edges: [{id, source, target}]}` → `{matches: {id: [urn]}, edgeMatches: {id: [edge id]}, errors: {id: why}, notes, dataVersion, elapsedMs}` | Which of these entities (≤ 1,000) match which rules (≤ 32). What display-rule chips use. A rule whose predicate is a Connections search is asked about the relationships in `edges` instead (≤ 1,000, each its id and its ends' urns) and answers in `edgeMatches`; a relationship with an end outside the View never matches. On a draft, the entities and relationships it changed, and the relationships at an entity it changed, are answered on the draft; `notes` says which rules keep the published answer for them |
| `POST /search/counts` | `{scope, items, waitMs, sessions}` → `{counts: {id: {count, status, sessionId, progress, error, lowerBound, approximate, note}}, dataVersion, elapsedMs}` | Exact matches per rule (≤ 32). Repeat with `sessions` until each is `complete`; a request works for at most 5 s whatever `waitMs` (0–60,000, default 1,000) says. On a draft, the published count moved by what the draft changed (a relationship rule's: by the relationships it changed and those at an entity it changed); `approximate` (with `note`): the published count, not moved |
| `POST /search/catalog` | `{scope, subject, waitMs, sessionId, refresh, valuesFor}` → every property of the View's entities — or, `subject: "relationships"`, of the relationships between them (never a rollup) — exactly | Repeat with `sessionId` until `complete`. Each key lists its 20 most held values; `valuesFor` names one key that lists every value kept for it (up to 1,000) — what merging near-duplicate values reads. On a draft, the draft's; a property's `rangeExact` is false where the draft took out a value at an end of its range (still a bound, maybe wider), and `notes` says so |
| `POST /search/ancestor-counts` | `{scope, sessionId, urns}` → `{counts: {urn: {count, typeCounts, displayName, entityType}}, status}` | Matches inside each container (≤ 2,000), from a search's session. `expired`: run the search again |
| `POST /search/exports` | `{scope, predicate, format: csv\|ndjson, columns, waitMs, sessionId}` → `{sessionId, status, rows, progress, format, columns, filename, downloadToken}` | Every match to a file; ≤ 200 property columns — a Connections search's edges with their [fixed columns](#connections-edges-as-results). Repeat until `complete`. Needs the **Export graph data** feature |
| `GET /search/exports/{sessionId}/download?token=` | → the file | For the user who exported it, for an hour |
| `POST /search` | `{query, limit, offset}` → nodes | Legacy free-text search |
| `POST /search/native?viewId=` | `{query, limit, timeoutMs}` → `{engine, columns, rows, rowCount, truncated, truncatedReason, limitApplied, timeoutMs, executedQuery, queryHash, elapsedMs, notes, requestId}` | Your own read-only Cypher, on FalkorDB and Neo4j. Not the rule above: it needs `workspace:native-query:read` with data-source access, or a direct share of `viewId` with `canQuerySource`; never an API key or a draft, and never a View's visibility alone. Never retried by the app. See [Native read-only queries: security](/docs/native-queries) |

**Errors**

| Status | When |
| --- | --- |
| `400` | A rule of the query broken (caps, types, values, placement, `regex`, `fulltext` where only a search's own results answer it, `subAggregation`, a Connections search that isn't the whole query), an unbounded text-only query, a View of another data source, an entity type the View doesn't show |
| `401` | Not signed in |
| `403` | No access to the workspace's data; a share link leaving its View, or following lineage or relationships ("This link can't follow lineage or relationships: they lead outside its view."); the CSRF header missing; an export feature off (`feature_disabled`); an expired download link |
| `404` | The View (`view_not_found: …`) or the data source isn't there |
| `422` | The body doesn't match the model |
| `429` | The graph is busy — retry after `Retry-After` |
| `501` | The data source's graph store has no search (FalkorDB has) |
| `504` | The request ran past its time (120 s for `/graph/` routes) |

---

## Display rules

### The rule

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string, 1–128 | Required in a `PUT` body, where the path's id wins. The UI mints `rule_<time>_<random>` |
| `name` | string, 1–120 | Unique in the View, ignoring case and surrounding spaces (`409`) |
| `color` | `^#[0-9a-fA-F]{3,8}$` | Use **6-digit** `#rrggbb`: the chip appends its own alpha |
| `icon` | string ≤ 64, optional | A Lucide icon name (unknown names show a box) |
| `predicate` | object | A predicate, [with restrictions](#what-a-rules-predicate-may-not-use) |
| `enabled` | boolean (true) | Off: kept, not evaluated |
| `createdAt` | string ≤ 64, optional | Stamped by the server; kept when a rule is replaced |
| `style` | object, optional | How the rule paints what it matches, besides its chip — see [A rule's look](#a-rules-look). Absent: the chip alone |
| `target` | `"entities"` \| `"relationships"` (`"entities"`) | What the rule applies to. `relationships`: its predicate is a Connections search (`kind: edges`), and it styles the lines of the relationships it matches, on the Graph canvas and the Context View. Left out of an entity rule as it is stored and exported |
| `invalid` | read-only | On read only: why a stored rule can't run as a rule |

Rules have no priority, description, owner or scope field. Narrow a rule with
its predicate (`entityType`, `descendantOf`); the View's own boundary always
applies.

### A rule's look

| `style` field | Type | Notes |
| --- | --- | --- |
| `chip` | boolean (true) | Show the rule's tag chip — on a relationship rule, at the middle of each line it styles |
| `fill` | boolean (false) | Entity rules: tint each matching card in the rule's `color` |
| `frame` | `"solid"` \| `"dashed"`, optional | Entity rules: draw a box round each matching card, in the rule's `color` |
| `dash` | `"solid"` \| `"dashed"` \| `"dotted"`, optional | Relationship rules: how each matching line is drawn, in the rule's `color` (absent: solid) |
| `width` | number 1–6, optional | Relationship rules: each matching line's width in pixels (absent: 2.5) |

Any other `frame` or `dash`, a `width` out of range, a `fill` or `frame` on a
relationship rule, or a `dash` or `width` on an entity rule, is a `422`. A rule saved without a `style` reads back without
one, and the UI saves none for a chip alone. A `style` travels with its rule
everywhere the rule goes: a library file, a View file, a draft's publish, a View
version.

```json
{"id": "rule_seed", "name": "Starting point", "color": "#3b82f6", "enabled": true,
 "style": {"chip": false, "fill": true},
 "predicate": {"kind": "property", "key": "status", "op": "eq", "value": "seed"}}
```

### What a rule's predicate may not use

A rule's predicate is checked as a search's is, and additionally may not use:

- `withinHops` or `path` — "A rule can't use 'within hops' or a path…"
- `edges`, unless the rule applies to relationships — and a rule that does
  must be a Connections search
- a lineage relationship of more than one hop, at either end of a
  relationship rule too — a rule is asked of every entity (or relationship)
  on the canvas
- `text` with `match` `regex` or `fulltext`

Relationships are otherwise allowed — "has a child tagged PII", "its parent is a
domain", "fed by a topic" — and name references too, which keep a rule working
in every environment. On a share link, a rule with a relationship isn't
evaluated: membership names it in `errors`, counts in its `error` ("This link
can't follow lineage or relationships…").

Each is a `422` on save. Rules stored without these checks — by a View file
import, a version restore, or a View created with rules in its config — come
back with `invalid: "<why>"`, are shown as **Can't be counted**, and are never
sent to be matched.

### How rules are evaluated

- **All-match.** Every enabled rule that matches adds its chip; the rules'
  order is the chips' order. A rule with `chip: false` adds none.
- **First-match for the look.** A card has one tint and one frame: the first
  enabled rule in the list that matches it with `fill` gives the tint, and the
  first with a `frame` gives the frame. A change decoration on a draft, a trace
  or a focus paints over both while it lasts.
- **Always in the View.** Membership and counts resolve the View's scope on the
  server; an entity outside the View never matches.
- **Chips** come from `POST /search/membership` for the entities loaded on the
  canvas, in batches of up to 1,000 URNs × 32 rules, asked again when a rule's
  predicate or the set of enabled rules changes (not on a rename, a recolour or
  a change of its look).
- **Lines.** On the Graph canvas, a relationship rule is asked about the
  relationships loaded (up to 1,000 a request, each by its id and ends; never
  containment, which is drawn as nesting). A line drawn between two visible
  containers for several relationships is styled when any of them matches; a
  roll-up never is. The first matching rule in the list gives a line its
  colour, dash and width; every matching rule with its chip on adds its chip.
  On the Context View the same rules paint its lines: a line is styled when
  any relationship it stands for matches — several between two rows, or some
  lifted to an ancestor row — and a roll-up member never makes it so (a line
  holding real relationships too is styled for theirs). Its chips show on the
  selected card's lines and on the line the relationship drawer is open on,
  and a hovered line's card names every rule that styles it. A trace keeps
  its own colours, and a dimmed or faint line keeps its own look.
  A relationship rule's count is its Connections search's. On a draft, both
  are the draft's: a relationship the draft added, changed or removed, and one
  it didn't change at an entity it changed, is judged on the draft's values
  and its ends as the draft holds them.
- **Counts** come from `POST /search/counts` in groups of 32, repeated with the
  returned `sessions` until complete.

### Where rules are stored

Published rules live in the View's config at
`layout.referenceLayout.displayRules`; a draft's rules live in that draft's
layout overlay, created on its first rule write from the published layout.
Every write changes **one rule** under a row lock, so people editing different
rules keep both edits, and none of them moves the View's `updated_at`. A
layout save never carries rules. When the draft is published its rules are
merged with the published ones by rule id.

Rules are part of the View's design: view versions keep them, and a View file
(`*.view.json`) carries them — with rule ids kept and URNs in their predicates
remapped on import — while saved queries stay behind.

---

## View library endpoints

All under `/api/v1/views/{view_id}` (the View's id, not a workspace path).
`branchId` addresses a draft's rules; saved queries and reusable changes belong
to the View whatever the branch.

| Method · path | Body → answer | Needs |
| --- | --- | --- |
| `GET /library[?branchId]` | → `{viewId, branchId, displayRules, savedQueries, reusableChanges, canEdit}` | Read |
| `GET /library/from-other-views` | → `[{viewId, viewName, sameSource, query}]`: the saved queries of the workspace's other Views the caller can read — those over this View's data source first (`sameSource`), then by View name — at most 500. Not for API keys: a script reads each View's `GET /library` | Read |
| `PUT /library/rules/{ruleId}[?branchId]` | a rule → the View's rules | Edit |
| `DELETE /library/rules/{ruleId}[?branchId]` | → the View's rules (no error when already gone) | Edit |
| `PUT /library/rules[?branchId]` | `{"ids": [...]}` → the rules, in that order (rules not named follow) | Edit |
| `PUT /library/queries/{queryId}` | `{name, description?, predicate}` → the saved query | Edit |
| `DELETE /library/queries/{queryId}` | → `204` (no error when already gone) | Edit |
| `PUT /library/queries` | `{"ids": [...]}` → the saved queries, in that order | Edit |
| `PUT /library/reusable-changes/{changeId}` | `{name, description?, op, target}` → the reusable change | Edit |
| `DELETE /library/reusable-changes/{changeId}` | → `204` (no error when already gone) | Edit |
| `PUT /library/reusable-changes` | `{"ids": [...]}` → the reusable changes, in that order | Edit |
| `GET /library/reusable-changes/from-other-views` | → `[{viewId, viewName, sameSource, change}]`, as `from-other-views` for queries — at most 500. Not for API keys | Read |
| `GET /library/export[?branchId]` | → a library pack, `Content-Disposition: attachment; filename="<view name>.library.json"` | Read |
| `POST /library/import?strategy=&dryRun=[&branchId]` | a library pack → an import result ([below](#importing-a-pack)) | Edit — **even for a dry run** |

A saved query answers `{id, name, description, predicate, createdAt, createdBy,
updatedAt, updatedBy}`. `name` is 1–120 characters and unique in the View;
`description` up to 500. Saved-query ids are unique across **all** Views, so a
script generates its own (`query_<uuid>`) rather than reusing one.

A reusable change — a bulk property change kept to run again — answers `{id,
name, description, op, target, createdAt, createdBy, updatedAt, updatedBy}`,
with the same bounds on `name` and `description`, ids unique across all Views,
and at most 200 in a View. `op` is a property job's operation
(`POST …/property-jobs`), kept as the job keeps it. `target` says where it reaches, never by id:
`{kind: "view"}`, `{kind: "hasKey", key}`, `{kind: "layer", layerName}`, or
`{kind: "search" | "custom" | "connections", predicate}` — each with `scopeMode`
`view` (the default) or `data_source`, except a layer, which is searched in the
View. A predicate is checked as a saved query's is, and a Connections search is
only a `connections` target. A target naming ids (`ids`, `edgeIds`, or a kind
such as `selection`) is refused with `422`. Reusable changes aren't part of a
library pack, and their routes refuse API keys (`403 api_key_not_allowed`):
they aren't on the reviewed API-key surface.

**Permissions.** *Read* is whoever can open the View (its visibility and
grants); anyone else gets `404`, as if it weren't there. *Edit* is `system:admin`,
the View's creator, `workspace:view:edit` in the View's workspace
(`workspace_member` and the admin roles — see [RBAC](/docs/rbac)), or an
`editor` grant on the View; anyone else gets `403` "Missing permission:
workspace:view:edit". `canEdit` in `GET /library` says which the caller has.

**Errors**

| Status | When |
| --- | --- |
| `403` | Not allowed to edit; CSRF header missing |
| `404` | The View doesn't exist, or the caller can't read it |
| `409` | "A rule named '…' already exists in this view." · "A query named '…' is already saved in this view." · "Query id '…' is taken." |
| `422` | An invalid predicate (with where and why), a rule-only restriction, "A view holds at most 200 display rules.", "A view holds at most 500 saved queries.", a pack that isn't one, a body that doesn't match the model |

---

## Library packs

### Format

```json
{
  "format": "synodic.view-library",
  "version": 1,
  "exportedAt": "2026-09-29T10:00:00+00:00",
  "source": {"viewId": "view_abc", "viewName": "Data Lineage"},
  "displayRules": [
    {"id": "rule_1", "name": "PII", "color": "#ef4444", "icon": "ShieldCheck", "enabled": true,
     "predicate": {"kind": "tag", "op": "hasAny", "values": ["PII"]},
     "createdAt": "2026-09-01T09:00:00+00:00"}
  ],
  "savedQueries": [
    {"id": "query_1", "name": "Tables", "description": "Every table",
     "predicate": {"kind": "group", "op": "and", "children": [
       {"kind": "entityType", "op": "in", "values": ["table"]}]}}
  ]
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `format` | yes | `"synodic.view-library"` |
| `version` | yes | `1` |
| `exportedAt` | no | Written by an export |
| `source` | no | `{viewId, viewName, branchId}`; the import dialog shows `viewName` |
| `displayRules` | no | Up to 200 rules. `id` and `createdAt` are optional |
| `savedQueries` | no | Up to 500 of `{id?, name, description?, predicate}` |

The server takes a pack without `format` and `version`, but the import dialog
and the publish script don't: always write both. An export writes rules as
stored and saved queries as `{id, name, description, predicate}`; nulls are
left out.

**JSON Schema**: `backend/common/schema/view-library.v1.json` describes the
pack and each item (the predicate schema included), rendered from the models the
import uses. Point an editor at it for completion while writing a pack by
hand. After changing the models, regenerate it with
`python -m backend.scripts.export_view_library_schema` (a test fails when it
is out of date).

### Importing a pack

`POST /api/v1/views/{view_id}/library/import?strategy=merge&dryRun=true`

| Parameter | Default | Meaning |
| --- | --- | --- |
| `strategy` | `merge` | `merge`: add what the View doesn't have — an item with the same name (ignoring case) **and** the same predicate is skipped. `copy`: add every item. `replace`: remove **all** the View's rules and saved queries, then add the pack's |
| `dryRun` | **`true`** | Say what would happen and change nothing. Send `dryRun=false` to import |
| `branchId` | — | Write the rules to this draft |

- Every added item gets a **new id** (`rule_<12 hex>`, `query_<12 hex>`); the
  pack's ids are only reported back as `sourceId`.
- A name already in the View gets a number: "PII (2)", "PII (3)".
- Each item is checked as it would be when saved. One that fails is
  **refused** with the reason, and the rest still import.
- An item whose predicate names entity types the View doesn't show is added
  with a warning: "Refers to entity types this view doesn't show: …" — and one
  whose Connections search names relationship types the View's semantic layer
  doesn't define, with "Refers to relationship types this view's ontology
  doesn't have: …" (none when the layer defines no relationship types).
- An item that would take the View past 200 rules or 500 queries is refused.

The answer:

```json
{
  "strategy": "merge", "dryRun": true,
  "items": [
    {"kind": "rule", "sourceId": "rule_1", "name": "PII", "action": "add",
     "newName": "PII (2)", "reason": null, "warnings": []},
    {"kind": "query", "sourceId": "query_1", "name": "Tables", "action": "skip",
     "newName": null, "reason": "Already in this view.", "warnings": []}
  ],
  "added": 1, "skipped": 1, "refused": 0, "removed": 0,
  "library": null
}
```

`removed` counts what a `replace` removes. After a real import, `library` holds
the View's library as it now stands.

### A pack by hand

1. **Start from the envelope**: `{"format": "synodic.view-library",
   "version": 1}`, and a `source.viewName` to label it in the import dialog.
2. **Write each rule's predicate** as you would a search's — easiest by
   building it in the Advanced Search panel and copying the JSON from
   **Options → JSON**, or from an export. Wrap several conditions in a group.
3. **Give each rule a name, a 6-digit colour, and optionally an icon.** Leave
   out `id` and `createdAt`: the import sets them.
4. **Add saved queries** as `{name, description, predicate}`.
5. **Dry-run it** against a View (below): every item says `add`, `skip` or
   `refuse` with a reason. Fix what's refused, then import.

Two complete packs — `governance.library.json` and `data-quality.library.json`
— and seven ready-to-run queries are in `docs/examples/search-and-rules/` in
the repository. A test imports every one, so they stay valid.

---

## Recipes

The recipes assume the sign-in above (`$B`, `$JAR`, `auth`). Find a View's
workspace and data source, and a data source's Views:

```bash
VIEW=view_abc
curl -s -b "$JAR" "$B/api/v1/views/$VIEW" | jq '{workspaceId, dataSourceId}'
WS=ws_…; DS=ds_…
curl -s -b "$JAR" "$B/api/v1/views/?dataSourceId=$DS&limit=200" | jq -r '.items[] | [.id, .name] | @tsv'
```

### Run a search

```bash
curl -s "${auth[@]}" -X POST "$B/api/v1/$WS/graph/search/advanced?dataSourceId=$DS" -d '{
  "predicate": {"kind": "group", "op": "and", "children": [
    {"kind": "entityType", "op": "in", "values": ["dataset"]},
    {"kind": "property", "key": "rowCount", "op": "gt", "value": 1000, "valueType": "number"}]},
  "scope": {"viewId": "'"$VIEW"'", "scopeMode": "view"},
  "options": {"results": "both", "pageSize": 100, "includeAncestorPath": true,
              "aggregations": [{"by": "entityType", "maxBuckets": 50}]}}' \
  | jq '{totalCount, status, cursor, hits: [.hits[].node.displayName]}'
```

- **Next page**: send the same body with `"cursor": "<cursor>"` in `options`.
- **Progressive**: add `"waitMs": 800`; while `status` is `running`, send it
  again with `"sessionId": "<sessionId>"`.
- **Without running it**: `POST …/search/explain` with the same body shows the
  Cypher and the resolved scope.

Every file in `docs/examples/search-and-rules/queries/` is a body for this
call: `-d @big-datasets.search.json`, after setting its `viewId`.

### Count a rule's matches

```bash
curl -s "${auth[@]}" -X POST "$B/api/v1/$WS/graph/search/counts?dataSourceId=$DS" -d '{
  "scope": {"viewId": "'"$VIEW"'", "scopeMode": "view"}, "waitMs": 1000,
  "items": [{"id": "pii", "predicate": {"kind": "group", "op": "and", "children": [
    {"kind": "tag", "op": "hasAny", "values": ["PII"]}]}}]}' | jq .counts
```

Repeat with `"sessions": {"pii": "<sessionId>"}` until `status` is `complete`.

### Save a query and a rule on a View

```bash
curl -s "${auth[@]}" -X PUT "$B/api/v1/views/$VIEW/library/queries/query_$(uuidgen | tr -d -)" -d '{
  "name": "Big datasets", "description": "rowCount over 1,000",
  "predicate": {"kind": "group", "op": "and", "children": [
    {"kind": "property", "key": "rowCount", "op": "gt", "value": 1000, "valueType": "number"}]}}'

curl -s "${auth[@]}" -X PUT "$B/api/v1/views/$VIEW/library/rules/rule_pii" -d '{
  "id": "rule_pii", "name": "PII", "color": "#ef4444", "icon": "ShieldCheck",
  "predicate": {"kind": "tag", "op": "hasAny", "values": ["PII"]}}'

curl -s "${auth[@]}" -X PUT "$B/api/v1/views/$VIEW/library/rules" -d '{"ids": ["rule_pii"]}'
curl -s "${auth[@]}" -X DELETE "$B/api/v1/views/$VIEW/library/rules/rule_pii"
```

Add `?branchId=<draft>` to the rule calls to change a draft's rules.

### Export a View's library, and import it into another

```bash
curl -s -b "$JAR" -OJ "$B/api/v1/views/$VIEW/library/export"          # <view name>.library.json
TARGET=view_xyz
curl -s "${auth[@]}" -X POST "$B/api/v1/views/$TARGET/library/import?strategy=merge" \
  --data-binary @"Data-Lineage.library.json" | jq '{added, skipped, refused, items}'     # dry run
curl -s "${auth[@]}" -X POST "$B/api/v1/views/$TARGET/library/import?strategy=merge&dryRun=false" \
  --data-binary @"Data-Lineage.library.json" | jq '{added, skipped, refused}'
```

### Build a pack programmatically

A pack is plain JSON, so any language can write one. This writes a rule and a
saved query per tier:

```python
import json

tiers = {"Gold": "#f59e0b", "Silver": "#06b6d4", "Bronze": "#ec4899"}

def tier_is(tier):
    return {"kind": "property", "key": "tier", "op": "eq", "value": tier.lower()}

pack = {
    "format": "synodic.view-library",
    "version": 1,
    "source": {"viewName": "Tiering"},
    "displayRules": [
        {"name": f"{tier} tier", "color": color, "icon": "Star", "predicate": tier_is(tier)}
        for tier, color in tiers.items()
    ],
    "savedQueries": [
        {"name": f"{tier} datasets", "predicate": {"kind": "group", "op": "and", "children": [
            {"kind": "entityType", "op": "in", "values": ["dataset"]}, tier_is(tier)]}}
        for tier in tiers
    ],
}
with open("tiering.library.json", "w", encoding="utf-8") as f:
    json.dump(pack, f, indent=2)
```

### Dry-run, then apply, to one View

`backend/scripts/publish_view_library.py` imports a pack and prints what each
View did. It uses only the Python standard library, so it runs from any
machine with Python 3.9 or later — from the repository as a module, or copied
on its own. Give it an [API key](/guide/api-keys) that may change views: it
checks the key, then sends it with every request, and nothing signs in, so it
works where password sign-in is off. Without a key it signs in with an email
and password.

```bash
export SYNODIC_BASE_URL=https://lineage.example.com
export SYNODIC_API_KEY=nxpat_…   # or SYNODIC_EMAIL and SYNODIC_PASSWORD (or --email / --password; prompted when unset)

python -m backend.scripts.publish_view_library tiering.library.json --view view_abc           # dry run
python -m backend.scripts.publish_view_library tiering.library.json --view view_abc --apply   # import
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--view VIEW_ID` / `--data-source DATA_SOURCE_ID` | one is required | The target |
| `--strategy` | `merge` | `merge`, `copy` or `replace`, as the import endpoint |
| `--apply` | off | Import. Without it the run is a dry run and nothing changes |
| `--branch BRANCH_ID` | — | Write the rules to this draft of each View. The id isn't checked: a wrong one makes rules nobody sees |
| `--base-url` | `$SYNODIC_BASE_URL`, else `http://localhost:8000` | The API |
| `$SYNODIC_API_KEY` | — | An API key to use instead of signing in. Read only from the environment, so it stays off command lines, and never printed. A paused, expired or revoked key stops the run before any View |
| `--email` / `--password` | `$SYNODIC_EMAIL` / `$SYNODIC_PASSWORD`, else a prompt | Used when no API key is set. The password is never printed |

### Publish a pack to every view of a data source

{brand} has no data-source-level library — rules and saved queries always
belong to a View. Publishing to a data source is a **fan-out**: the script
lists every View of the data source that you can read
(`GET /api/v1/views/?dataSourceId=…`, page by page) and imports the pack into
each one.

```bash
python -m backend.scripts.publish_view_library governance.library.json --data-source ds_abc
```

```text
Dry run: 4 display rules and 3 saved queries into 3 views (strategy merge)

View               Would add  Skipped  Refused  Removed  Warnings  Result
-----------------  ---------  -------  -------  -------  --------  -------------------------------------------------
Finance (view_a1)  7          0        0        0        0         ok
Sales (view_b2)    5          2        0        0        1         ok
Ops (view_c3)      -          -        -        -        -         HTTP 403: Missing permission: workspace:view:edit

  Sales (view_b2): rule “Needs owner”: Refers to entity types this view doesn't show: dataset

Nothing changed. Run again with --apply to import.
```

Review the dry run, then run it again with `--apply`. Views you can read but
not edit answer `403`, as above: ask for edit access to them, or accept that
they are left out. Views created later don't get the pack — run the script
again (`merge` skips what a View already has).

**Exit status**: `0` when every View took the pack with nothing refused; `1`
when a View refused an item or answered with an HTTP error, or the data source
has no View you can read; `2` for a bad argument, a file that isn't a pack, or
a failed sign-in. That makes it safe in CI: a dry run that exits `0` means the
real run will do what it listed, unless the Views change in between.

### Export every match to CSV

```bash
BODY='{"scope": {"viewId": "'"$VIEW"'"}, "predicate": {"kind": "group", "op": "and", "children": [
  {"kind": "tag", "op": "hasAny", "values": ["PII"]}]}, "format": "csv", "columns": ["owner", "rowCount"]}'
curl -s "${auth[@]}" -X POST "$B/api/v1/$WS/graph/search/exports?dataSourceId=$DS" -d "$BODY"
# repeat with "sessionId" added to the body until "status" is "complete", then:
curl -s -b "$JAR" -o pii.csv \
  "$B/api/v1/$WS/graph/search/exports/$SID/download?dataSourceId=$DS&token=$TOKEN"
```

---

## What is not supported

- **No data-source, workspace or organisation library.** Display rules and saved
  queries belong to one View. "Publish to a data source" is the fan-out above;
  there is no bulk endpoint, and a View created later doesn't inherit anything.
- **Saved queries keep only the predicate** — not the scope mode, options,
  aggregations or sort.
- **"Mine" searches stay in one browser**: no API, no sync, not in any export.
- **A View file (`*.view.json`) carries display rules but not saved queries**;
  export the library for those.
- **No custom recipes** without a code change (`panel/recipes/recipes.ts`).
- **Rules only add chips.** No node colour, hiding, priority, first-match,
  description, owner or per-rule scope.
- **A rule can't use** `withinHops`, `path`, lineage relationships past one
  hop, or `regex` or `fulltext` text.
- **Share links can't follow lineage or relationships**: `related`, `path`,
  `withinHops` and `edges` answer `403` for them, as do rules that use them.
- **Relationships tested from each candidate follow lineage 3 hops**. Up to 10
  goes for one in the top-level AND asking for at least one relative — walked
  from the entities it names, or traced from what its condition matches (one a
  query); "no", "every" and counts that deep are Cypher's (Cypher tab → Edit
  and run). Complete end-to-end lineage is the Trace feature's job.
- **Edge keys kept in the JSON take presence and equality only** (`isSet`,
  `isNotSet`, `eq`, `neq`, `in`, `notIn`). A key of a nested object reads as
  present when it is only nested.
- **A relationship's condition tests a relative's native properties**: a value
  kept as raw JSON (`propertiesRaw` — a nested object, a list of objects, a
  name past the native budget) doesn't match there.
- **Path patterns return at most 128 routes**; relationships return the
  complete sets.
- **Connections are direct edges only.** Multi-hop connections — the edges of
  every route of up to N hops from a From match to a To match, with conditions
  on the entities between — are future scope. Until then, a path pattern lists
  routes, and a relationship tests reach.
- **A Connections search's ends read native values only**: a value kept as raw
  JSON doesn't match at either end. It runs on the uncapped engine, so not with
  `DEEP_SEARCH_ENGINE=legacy` or on a branch the projection hasn't caught up
  with. Its order is fixed, and it has no facets.
- **`regex` text matches** and **`subAggregation`** are in the model but
  refused. **`fulltext`** (a search by words) is answered only in a search's
  own results, on the uncapped engine.
- **A draft's matches aren't searchable**: searches and exports read the
  published graph. Counts, chips and the catalog are the draft's — main's answer
  corrected for each entity the draft changed, in Python on the draft's values
  (`common.predicate_eval`), a commit's entities folded in as it lands — except
  for a rule that follows relationships, tests the View's layers, reads a field
  only the platform keeps or names an entity the draft changes: that rule keeps
  main's answer for what the draft changed, flagged `approximate`. A
  relationship rule is corrected for each relationship the draft changed and
  each at an entity it changed, the same holding for its From and To. Main's
  relationships are read only at the entities the draft moves into or out of
  a rule's From or To (a change no rule reads moves no match, so none is read
  there), and only once they are counted within what is left of
  `GRAPHVER_DRAFT_SEARCH_MAX_DELTA` (200,000), by a count that stops just
  past it: what an entity costs is bounded by the cap, however many
  relationships it holds. Once those and the changed entities pass it, the
  count is main's, flagged. A later commit is folded in, as for entity rules:
  only the relationships and entities it wrote are read, each as the draft
  held it before the commit and as it holds it now — unless the commits
  deleted a relationship or an entity, wrote or retyped one of the
  hierarchy, gave an entity another urn or wrote more than half the draft,
  or the rules' relationship types now resolve otherwise: then it is read
  whole. Not on a fork. Draft *rules* are kept per draft.
- **No live updates**: other open sessions see a rule change when they next
  load the View.
- **An import's dry run needs edit permission**: readers can't preview one.
- **A condition can't name the entity's own layer**: "feeds a layer other than
  its own" names the layer — `layer:"Finance" feeds(NOT layer:"Finance")` —
  with one such condition per layer, joined by `or`, for every layer at once.
- **No per-user rate limit on search** (`DEEP_SEARCH_RATE_LIMIT_PER_MIN` is not
  enforced): load is shed with `429` when the graph is busy.
- **The panel's Options tab** (page size, candidate cap, grouping) doesn't
  change what the panel sends; call the API for other options.
- **FalkorDB only**: other graph stores answer `501`. Native queries
  (`/search/native`) run on FalkorDB and Neo4j.
- **Native queries take no API key, parameters or more than one statement**,
  and read the published graph only.

---

## Where the code lives

| Concern | File |
| --- | --- |
| Query, scope, options, responses | `backend/common/models/search.py` |
| Operator meanings | `backend/common/search_semantics.py` |
| Validation, scoping, routing, name resolution | `backend/app/services/advanced_search_service.py` |
| Cypher: relationships, path patterns, edge filters | `backend/app/providers/falkordb_deep_search.py` |
| Name paths to entities | `backend/app/providers/falkordb_search/refs.py` |
| Connections: plan, statements, answer, explain | `backend/app/providers/falkordb_search/edges.py` |
| Where an edge keeps a property | `backend/common/edge_properties.py` |
| What every construct means, in Python (the test oracle) | `backend/graph/adapters/stub_deep_search.py` |
| Search endpoints | `backend/app/api/v1/endpoints/graph.py` |
| Rule, saved query, pack models | `backend/common/models/view_library.py` |
| Library storage and import | `backend/app/services/view_library.py` |
| Library endpoints | `backend/app/api/v1/endpoints/views.py` |
| Schemas | `backend/common/schema/searchquery.v1.json`, `searchoperators.v1.json`, `view-library.v1.json` |
| Publish script | `backend/scripts/publish_view_library.py` |
| Examples | `docs/examples/search-and-rules/` |
| Panel, Code mode, templates | `frontend/src/components/canvas/search/` |
| Property Manager and rules UI | `frontend/src/components/canvas/property-manager/` |
