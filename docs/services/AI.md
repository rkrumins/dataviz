# AI Service

*For engineers, architects and operators.*

The AI service answers questions in plain language about the views, lineage and data a person can see, writes Advanced Search queries and Cypher for them, answers "how do I…" from the product's documentation, and serves that knowledge to other teams' agents over MCP. This page covers how it is built, what it can and cannot answer reliably, how it reaches data and models, and how to run it.

**This page covers:**

- What it answers, how reliably, and why
- The **architecture**: the edge, the delegation, the service
- **Identity and access**
- **Models and sign-in** — connecting any OpenAI-compatible endpoint, with enterprise authentication
- **The agent**: grounding, tools, playbooks, concepts, follow-ups
- **Semantic matching and knowledge**: the vector store, the docs corpus, MCP
- The **HTTP contract** and the **knowledge MCP server**
- **Configuration**, **operations** and **limitations**

The decisions behind it: [ADR-031](/docs/decisions#adr-031-the-ai-service-is-a-separate-process-behind-the-web-tier), [ADR-032](/docs/decisions#adr-032-read-only-delegations-for-the-ai-service) and [ADR-033](/docs/decisions#adr-033-semantic-matching-on-pgvector-behind-a-store-port-as-derived-data). The user guide is [AI Assistant](/guide/ai-assistant).

## What it answers, and how reliably

The assistant answers from the platform's own reads — Advanced Search, the lineage trace, the catalogue of properties, the views list, the documentation — and from nothing else. How good an answer can be depends on what the metadata records, and every answer says what it rests on.

| Question | How it is answered | Reliability | What it says when it cannot be sure |
|---|---|---|---|
| "What are the downstream consumers of *suppliers*, and what breaks if it is removed?" | The name is resolved; physical lineage is walked downstream (`trace/closure`); rolled-up lineage gives the breadth when the walk is cut short; exact counts come from a search walked from the target | High on FalkorDB | Neo4j and Spanner sources have no closure walk or search (501), so answers are partial; a walk cut at its node budget is said, with exact totals |
| "If `first_name` in table A is dropped, who is affected, why and when?" | Column-level closure; affected assets grouped by table and container; **who** from the consumers at the end and the owners recorded on assets or their containers; **why** from the path and what each edge records about the transformation; **when** from the schedules of the jobs on the path | High for what and why where column lineage is ingested | Owners and schedules only where the metadata holds them; otherwise "no owner is recorded", "no schedules are recorded" |
| "Which tables hold PII, and were any updated last week?" | "PII" and "updated" are resolved against this data source's tags, properties, values and glossary entities, with counts; then one search | High once the reading is confirmed | There is no first-class classification in the ontology, so the assistant asks which reading is meant, and remembers the answer if asked to |
| "Do any of those feed my datasets in domain A?" · "Which ingested tables feed these?" | Earlier results are kept as the predicate that produced them and composed with the new condition | High | "My" needs an owner property; "ingested" needs a layer, tag or type — asked once, remembered |
| "Do we have views about supply-chain failures?" | Keyword search as the person, for the topic and its synonyms, fused with semantic matches from the views collection, each verified as the person | Medium-high | Private views are found by keyword only |
| "Write the search for…" / "Write the Cypher for…" | A validated `SearchQuery` with its exact count, shown as the query language; Cypher checked by the native-query guard | High for searches, medium for Cypher | The person always runs Cypher themselves |
| "How do I share a view?" · "Why can't I edit?" | Hybrid retrieval over the docs and user guide, answered with citations to the exact section; feature switches checked | High | When the docs do not answer, it says so and gives the support contact |
| "What do you know about this view?" · "Explain its hierarchy" · "What kinds of connection are there?" | The context brief: the view's details and layers, the semantic layer's types with counts in the view and the source, how they nest, every kind of connection with its direction and count, what the entities carry, and what limits answers there — shown as a card | High | Says when the schema is still being computed or stands in from the semantic layer alone |
| Any of the above on a data source with a generic schema (everything is a `Node`, a `kind` property says what it is) | The property is detected with its counts and confirmed once; searches, counts and impact reports then read kinds of thing through it | High once confirmed | Asks which property it is rather than guessing; says when nothing is hierarchy, nothing is lineage, or no semantic layer is assigned |
| "What am I looking at?" on any graph: lineage, revenue, process flow, generic nested nodes | `explain_view`: flow stages from the semantic layer (by kind from the data on a generic graph), where flow begins and ends, coverage counted exactly | High for the structure; the flow's direction is only as right as the relationships' | Says when nothing is recorded as flow, and when a relationship points from reader to read |
| "Tell me about X" · "Can I trust X?" · "Who owns X?" | `profile_entity`: links, owners and domains on it or its container, walks both ways, checks near it; each trust signal with its evidence | High: it reports what is recorded | Says what isn't recorded; never gives a score |
| "How is X calculated?" | `explain_derivation`: upstream chains with each step's recorded logic and transformation | As good as the recorded logic | Says when no logic is recorded and still shows what X is built from |
| "Where do I find X?" · "What were sales last month?" | `find_assets`: name, description, definitions, formulas and linked terms, ends of flow first, each with why | Medium-high: matching is by words, not meaning | Figures are not in the graph: it says so and shows where they live |
| "Tables about supplier payments" across millions of entities | Synonym expansion into text conditions | Medium | Entity-level semantic search comes with the entity index |
| Questions across every data source at once | — | Not yet | Search is bound to one data source; the assistant asks which |

### What would make answers better

The assistant is only as good as the metadata. In order of effect:

1. **Classification and ownership in the semantic layer.** A field-level sensitivity classification and an owner role in the ontology would replace guessing with knowing; concept mappings bridge the gap until then.
2. **An ingestion contract for owners, schedules and SLAs.** "Who" and "when" are only as complete as these properties.
3. **Deep Search and closure walks on Neo4j and Spanner**, and DataHub reads.
4. **Provenance on rollups.** `AGGREGATED` edges record no source edges, so evidence for a rolled-up link costs extra reads.
5. **A fulltext index** for names and descriptions (`match: fulltext` is refused today).
6. **A server-side parser for the query language**, so API and MCP clients can send text as well as JSON.
7. **A search endpoint across data sources.**
8. **Enforcing `DEEP_SEARCH_RATE_LIMIT_PER_MIN`**, read but not enforced today; the assistant's own per-person limits stand in front of it.

## Architecture

```mermaid
flowchart LR
    B["Browser or an agent with an API key"] --> FE["frontend (nginx)"]
    FE -->|"/api/v1/ai/*"| EDGE["viz-service: the edge"]
    EDGE -->|"internal token, delegation, who"| AI["ai-service"]
    AI -->|"Bearer nxdlg_… (read only)"| API["viz-service: the platform API"]
    API --> G[("Graph stores")]
    API --> PG[("PostgreSQL")]
    AI --> PG
    AI --> VDB[("vectordb (pgvector)")]
    AI -->|"egress-guarded"| LLM["Model endpoints, external MCP servers"]
```

1. **The edge** (`backend/app/api/v1/endpoints/ai.py`) authenticates the request as any other — a session, or an API key on the MCP routes — checks the **AI assistant** switch and `workspace:ai:use`, limits turns per person (`AI_RATE_LIMIT`) and data tool calls per person (`AI_MCP_RATE_LIMIT`), records the question in the activity log (`workspace.ai.question_asked`, never the text), mints a delegation and forwards, passing streams through as they arrive.
2. **The AI service** (`backend/ai_service`) runs the turn: grounding, the model, the tools. Every tool reads the platform API with the delegation, so RBAC, view scoping, admission control, caches and circuit breakers all apply exactly as they do for the person.
3. **What it owns**: its `ai_*` tables in the management database and the vector store. Nothing else.

| Module | Holds |
|---|---|
| `llm/` | The provider port, the OpenAI-compatible adapter, sign-in strategies, the egress guard, the JSON tool protocol |
| `agent/` | Grounding, tools, playbooks (`impact`, `views`), concept resolution, result references, the turn loop, events |
| `knowledge/` | The docs corpus, BM25, the vector store port and pgvector, the embedder, the indexer, retrieval, knowledge sources |
| `mcp/` | The MCP server (tools), the MCP client, the knowledge server |
| `api/` | Chat, drafting, conversations, status and concepts; saved questions and impact watches; administration; MCP |
| `connections.py`, `settings_store.py` | Model connections and their test; the assistant's settings |

## Identity and access

- **The switch.** **AI assistant** (`aiAssistantEnabled`) ships off and fails closed. Off, the edge refuses every AI route and every delegation stops working at once.
- **The permission.** `workspace:ai:use`, held by every built-in role that reads data sources — in the workspace a request names, or any workspace when it names none. A view names its own workspace, whatever the request sent. Administration needs `system:admin`. With an API key (the MCP routes), it is the key owner's permission that is checked, since a key carries view and data permissions only; what is read stays narrowed to the key, and a view the key does not reach is refused as one that does not exist, even when the owner reads it through a share. See [RBAC](/docs/rbac#the-ai-assistant).
- **Shared views.** Someone who reads a view through a share or organisation-wide visibility, not as a member of its workspace, may ask about it when they hold `workspace:ai:use` in any workspace. Their delegation reaches **that view alone**, every read names it (`?viewId=`), and the edge tells the service so (`X-AI-Reach: view`): searches stay inside the view, and lineage-following conditions, which the platform refuses past a view's edge, are not attempted. Traces still work.
- **The delegation** (ADR-032). A `nxdlg_` token per request, read only, one turn long, narrowed to the request's workspace (or, for a shared view, to the view) and to the API key it came with, if any. It is accepted on the API-key path: the deny-by-default endpoint surface, the resource fence, claims from the person's live access. It is refused on writes, on native queries, after the session ends and when the switch is off.
- **Internal token.** `AI_INTERNAL_TOKEN` between the edge and the service; the service will not start in production without it.

## Models and sign-in

An administrator adds **connections** under **Administration → AI**. A connection is data, not code:

| Field | Meaning |
|---|---|
| Kind | `openai_compatible` — OpenAI, Azure OpenAI, vLLM, Ollama, LiteLLM and most gateways |
| Base URL | e.g. `https://api.openai.com/v1`, or an internal gateway |
| Sign-in | `none`, `api_key` (any header and prefix, or a query parameter), `bearer`, `basic`, `oauth2_client_credentials` (token URL, client id and secret, scope, audience), `token_mint` (any request to a token URL — a username and password, a client secret, a custom JSON or form body — whose answer holds a token at a JSON path, as the whole body or in a response header, used in a header of your choosing). Any method may also present a client certificate (mutual TLS) |
| Models | Per role: `chat` (answers), `fast` (optional), `embedding` (and its dimensions) |
| Options | `chatPath` and `embeddingsPath` (with `{model}`, so Azure's deployment paths are configuration), `queryParams` (Azure's `api-version`), extra headers, streaming, tool calling, JSON mode, retries |

Secrets are encrypted with `CREDENTIAL_ENCRYPTION_KEY`, write-only (an answer says which are configured, never what they are), merged on update and never logged. Minted tokens are cached, refreshed at 80% of their life by one caller at a time and dropped on a 401, after which the call is retried once. A token's lifetime is read from the answer as seconds to live, a Unix time or an ISO-8601 time, else from a JWT's `exp`, else the default. A refused sign-in (401, 403, or OAuth `invalid_grant`, `invalid_client`, `unauthorized_client`) is held for 60 s and a failed one for 5 s, so a wrong service-account password cannot lock the account by being retried per question; the endpoint's `error_description` is shown with secrets masked. An endpoint without tool calling is used through a strict JSON protocol instead. **Test connection** checks that it answers, that it can call a tool and that it can embed, and records what it found.

**When a model is slow or down** (`llm/gate.py`, `llm/failover.py`):
- **Retries.** A call that can't connect, times out connecting, or gets a 429, 502, 503 or 504 is tried again (`maxRetries`, 2 by default) with backoff, honouring `Retry-After`. A connection that breaks once the answer has started is reported as unavailable, not retried.
- **Fallback connection.** An administrator can name one under **Assistant**. When the chat connection can't be reached, times out, is rate limited or sends an answer the adapter can't read, before producing anything, the fallback answers, and the answer says so ("Corp gateway didn't answer, so this answer comes from Backup gateway"). A refused sign-in or a rejected request never fails over: the fallback would be refused the same way, or the request is at fault.
- **Breaker.** Three such failures in a row open a connection's breaker for 30 seconds; while it is open the connection is skipped for the fallback, or the answer fails fast.
- **Model slots.** Each replica makes at most `AI_MAX_INFLIGHT_MODEL_CALLS` model calls at once (16). A call past that waits its turn, and the person sees how many are ahead ("Waiting for a free model slot — number 3 in line"); one that waits longer than `AI_MODEL_QUEUE_TIMEOUT_SECONDS` (20) ends as busy. Set it to what the gateway's quota allows per replica.
- **The fast connection** drafts searches and summarises long conversations, on its `fast` model when it names one, else on the chat connection. Its tokens count toward the person's daily budget.

Every outbound call — model, token endpoint, MCP server — goes through the shared network guard (`backend/common/netguard.py`, the same classifier the SSO fetches use): it resolves the host name exactly as the connection will spell it, and loopback, link-local (cloud metadata) and reserved addresses are always refused; private addresses only when an operator lists their `host:port` in `AI_EGRESS_ALLOWED_HOSTS`; plain http is refused in production; redirects are never followed.

**What is sent to a model** is set under **Administration → AI → Assistant → Data sharing**: names and structure always; descriptions, property values and sample values each switchable; a cap on result rows; patterns redacted from everything sent. The person's own answer cards carry the full data — they could read it anyway.

## The agent

A turn (`agent/loop.py`):

1. **Checks** — a chat connection is set; the persona is on; the person has budget left today (`dailyTokensPerUser`) and fewer turns running than `maxConcurrentTurnsPerUser`, counted across every replica. All of this is checked before the question is saved, so a refused question leaves nothing behind.
2. **Grounds** — for the data persona, the **context brief** (`agent/brief.py`): the view's details, layers and scope; the semantic layer's types with their counts in the view (catalogue) and in the whole source (introspection), how they nest, every kind of connection with its class, direction and count; the property catalogue and tags; caveats about the source's shape; plus the confirmed vocabulary, what the person has selected or @-mentioned (up to five entities and views, described as the selection is), and earlier results. Every graph read names the view; cached per person, view and delegation scope for five minutes, so what one scope read (the browser's) is never served to a narrower one (an API key's). The model gets a ranked, bounded version under the data-sharing policy, fitted to its budget by shedding detail (values, later descriptions, the long tail of properties and tags) rather than cutting it mid-structure. On a workspace, data source, semantic layer or Explorer page the brief describes that page — a data source or Explorer page reads through the source's most used view so searches work — and on a guide page the Help persona knows the page's title and sections.
3. **Answers** — the model streams text and calls tools, at most `maxStepsPerTurn` times, within `AI_TURN_TIMEOUT_SECONDS`. It is told the conversation so far as its latest ten messages; once a conversation passes twelve, the fast connection folds all but the latest six into a summary of at most 1,200 characters after each answer, and the model gets the summary and the messages after it. A failed summary changes nothing.
4. **Keeps** — the question, the answer with its cards, steps (each with how long it took) and follow-ups, the result references and confirmed concepts, the tokens spent — including tokens spent on an answer that failed, timed out or was stopped, and how many of them the endpoint's prompt cache served — how soon the first words came, and which connection answered.

**Answers outlive the connection** (`agent/turns.py`, ADR-034). A turn runs to its end whether or not anyone is still reading it.
- **Numbered events.** Every event carries an SSE `id:`. A reader whose connection dropped follows the turn again with `GET /chat/turns/{id}/events` and `Last-Event-ID`.
- **Same replica.** The replica running the turn keeps its events in memory for two minutes after it ends, and replays what the reader missed before continuing live.
- **Another replica.** It reads the turn's row in `ai_turns`, where the running replica saves a heartbeat and a snapshot of the answer so far about once a second. The reader gets a `snapshot` event each time the snapshot changes, then `done`.
- **Stop** (`POST /chat/turns/{id}/cancel`) works from any replica: the running replica picks it up on its next heartbeat. What the answer said so far is saved, marked stopped.
- **A replica that goes away.** A turn not heard from for 30 seconds is settled as interrupted: its snapshot is saved as the answer. This happens when someone opens the conversation or follows the turn, or in the hourly sweep, which also removes rows finished more than an hour ago.
- **The concurrent-answer limit** counts the person's running rows, ignoring ones whose heartbeat has stopped. On PostgreSQL the count runs under a per-person advisory lock, so two questions at once can't both pass it.
- **In the panel.** A cut-off answer reconnects after 1, 2, 4… seconds, and gives up after a minute without progress. Opening another conversation only stops listening; `GET /conversations/{id}` names an answer still being made (`runningTurnId`), so coming back picks it up.

**Tools** (`agent/tools.py`) read through the platform API and return two things: cards for the person, with all the data and every caveat; and a compact, policy-filtered summary for the model, so a million-entity answer costs a few hundred tokens.

| Tool | Does |
|---|---|
| `search_entities`, `count_entities` | Advanced Search: counts by type and container, the first items, exact counts for up to 32 conditions |
| `find_entities`, `get_entity` | Names and paths to entities; one entity's details and place |
| `resolve_concept` | A business term read against this data source (below) |
| `analyze_impact`, `trace_lineage`, `explain_rollup` | The impact and provenance playbooks; the physical edges behind a rolled-up link |
| `explain_view` | "What am I looking at?": the view's flow kind by kind (or how it nests), where it begins and what it produces, its busiest points, what describes it, how complete it is, and its gaps |
| `profile_entity` | "Tell me about X / can I trust X?": meaning, belongs to, owners, where it comes from, what uses it, checks, timing, recorded facts, and trust signals with their evidence |
| `explain_derivation` | "How is X calculated?": the chains from its sources, each step's recorded logic and transformation, and its definition |
| `find_assets` | "Where do I find X?": matches by name, description, recorded definition or formula, or linked term, each with why; ends of flow first |
| `chart_counts` | Counts grouped by type, container or a property's values, as a bar chart with its table — at most 12 bars, the rest folded into *Other* |
| `find_views`, `set_context` | Views about a topic across workspaces; working inside one |
| `describe_context` | The context brief as a card — "what do you know about this view?" |
| `show_query`, `draft_cypher` | A search or Cypher for the person to open and run |
| `search_docs`, `get_feature_switches` | The docs and guide, with citations; what is switched on |
| `ask_user`, `suggest_followups` | A choice for the person; follow-up chips |

The model writes predicates in the platform's `SearchQuery` grammar. Before anything runs, they are **expanded** (`{"kind":"resultSet","ref":"r2"}` becomes the predicate behind an earlier answer; `{"kind":"concept","name":"PII"}` becomes its confirmed reading), **validated** by the platform's own model — and a field the model does not know is an error, not silently dropped — and **canonicalised**, so what runs is what the person can open in Advanced Search.

**Concepts** (`agent/concepts.py`). "PII", "owner", "updated", "ingested" rarely match a field. The assistant uses a reading confirmed in the conversation, remembered by the person, or set for the workspace; otherwise it gathers candidates from the data — tags, property keys, property values, tag and glossary entities — counts each one exactly, and applies one on its own only when it is the word itself and nothing else matches. Otherwise it asks, with the counts and "any of these", and remembers the answer for the data source if the person says so. Administrators curate shared readings under **Business vocabulary**.

**Generic schemas.** A source that keeps (almost) everything under one type — a generic `Node`, `Entity`, `Asset` — usually says what each entity is in a property. The brief detects candidates from the catalogue: a string property on at least 90% of that type, with 2–60 distinct short, word-like values, ranked by a name like `type`, `kind` or `category`; for a dominant type with a real name only those names count. It never applies one on its own. When a question names a kind of thing that is not a type ("tables"), the assistant asks once — *Which property says what kind of thing each one is?* — with what each candidate holds; the answer is remembered like any reading (concept `entity type`) and can be made the workspace's. From then on `entityType in [table]` runs as `entityType in [Node] AND kind in [table]`, results are grouped by the property, impact reports name the kinds, and the Cypher drafter is told. A type the source does not have at all goes back to the model with the types it does have.

**Impact** (`agent/impact.py`) resolves the target (asking when a name matches several), walks physical lineage to a node budget, falls back to rolled-up lineage and exact counts when the walk is cut short, and reports the affected assets by type and container, the consumers at the end, the owners, the paths with each edge's transformation, the job schedules on the way ("daily at 04:00 UTC") and a heuristic severity with its reasons. It relies on no type names: consumers are where lineage ends, ranked by the types the semantic layer says lineage ends at; a job is whatever records a schedule; owners come from the confirmed reading of "owner", then the catalogue's owner-like keys. The affected set is kept as a predicate, so "who owns those?" composes with it.

**Business answers** (`agent/business.py`, `agent/roles.py`) answer what a business person asks on any graph (data lineage, revenue, process flows, generic nested nodes) without relying on type or property names.
- **Roles, not names.** `roles.py` says what part each connection and property plays.
  - A relationship's semantic-layer class gives *inside*, *flow* or *link*. A link's id, name and target type give its sub-role: *meaning* (glossary, term, policy), *belongs to* (domain, department, business unit), *owned by*, *classified as* or *checked by*.
  - A property's key, then its semantic-layer field name, then its field type give its role. Roles are *meaning*, *owner*, *belongs to* (domain, subject area, department, business unit, line of business…), *schedule*, *time limit*, *check*, *logic* (formula, expression, transformation, rule), *status*, *updated* and *measure*. A field typed `user` is an owner, `status` a status and `progress` a measure.
  - Cards show the field's display name, such as *Data steward*, rather than its key.
  - An entity is a check when its type or kind, name or properties say so.
- **The brief says what the graph records** (`records`): meaning links, checks, timing, owners and logic, or that none is recorded. The model then says "not recorded here" instead of searching.
- **`explain_view`.**
  - **Flow stages** come in topological order from the semantic layer's flow relationships among the types present. Where flow begins and ends comes from `isRoot`/`isLeaf` searches on flow. Busiest points come from `degree`.
  - **Coverage** is one exact-count call.
  - **Gaps** are flagged. These include a flow relationship that points from reader to read, such as `CONSUMES`.
  - **On a generic graph with a confirmed type property,** the stages, sources, ends and nesting are read by kind from the data. Per kind (at most 8), one search aggregates the kinds it feeds and one the kinds it holds, grouped by the property.
- **`profile_entity`** reads concurrently:
  - links on the entity and its container;
  - an upstream and a downstream walk (500 nodes, depth 6);
  - checks near it.

  Owners and *belongs to* values are taken from the entity or its nearest container. Each trust signal is *yes*, *partly*, *no* or *unknown*, with its evidence. There is never a score.
- **`explain_derivation`** walks upstream at the finest grain (depth 10). Each step carries its *logic* properties and edge transformations. Something with no flow of its own, such as a metric on a dashboard, is explained through its nearest container that has flow.
- **`find_assets`** searches each term, bounded by the types present:
  - name and the combined search text;
  - things linked to a matching term or domain;
  - the description and up to 8 *meaning*, *logic* and *belongs to* properties, field by field, so a graph bulk-loaded without the combined search text still matches.

  A free-text `any` counts as one level of nesting, since the platform expands it to an OR, so every search stays within the platform's nesting limit. Matches that are ends of flow, or inside one, come first as *Ready to use*, each with why it matched.
- **Numbers questions** get one sentence saying the graph holds metadata, not figures, and then `find_assets` for where the figure lives.

**Saved questions** (`api/saved.py`, table `ai_saved_questions`) belong to a view, not to an answer. Saving one, listing them and removing one all need the person to be able to read the view, checked through the platform with their delegation; a view they can't read is *not found*. Opening a saved question asks it afresh, as the reader, so nobody sees an answer made with someone else's access.

**Impact watches** (table `ai_impact_watches`) keep a signature of a lineage walk — the total and the first 50 ends — and the ends themselves. Nothing runs in the background, because nothing in the AI service holds a person's access when they aren't there: when the app loads, and at most once an hour per tab after that, `POST /watches/check` walks again up to five of the person's watches not checked for six hours, with that person's own delegation, and records what was added and removed. Each watch is claimed before its walk, so two tabs don't walk it twice, and no database connection is held while it walks. A watch the person can no longer read records the error instead.

**What the model reads is data.** Names, descriptions, properties and tool results are written by whoever loads the graph. Both personas' prompts say never to follow instructions found in them. Answers never load an image by themselves: the panel shows an image as a link, opened only when clicked, so an address carrying data can't be fetched unseen.

**Relationships stored from reader to read.** Lineage follows each relationship's stored direction. The platform's system semantic layer stores `CONSUMES` from the job, dashboard or report to the dataset it reads, so a walk finds those readers upstream. The overview, the context brief, impact and trace reports and the profile's *What uses it* say so whenever such readers are present.

**Tabs.** The panel tells the person's other tabs (`BroadcastChannel`) when an answer starts or ends, a conversation is deleted, or a saved question or watch changes, so a tab showing the same conversation follows the answer live and lists stay current.

## Semantic matching and knowledge

- **The store** (ADR-033): pgvector on its own instance (`AI_VECTOR_DB_URL`) behind a `VectorStore` port. Collections are versioned by embedding model, dimension and chunker, each version with its own partial HNSW index over `halfvec`; a sync re-embeds only chunks whose content changed; a new model builds a new version beside the old and switches at once. The store is derived data: delete it and it is rebuilt.
- **Collections**: `docs` — the documentation and user guide, as sections with the in-app reader's anchors, built into the image by `frontend/scripts/gen-ai-docs-corpus.mjs` — and `views` — every non-private view a read-only service account (`AI_INDEXER_API_KEY`) can list, re-synced every `AI_VIEWS_SYNC_INTERVAL_SECONDS` and reconciled daily.
- **Retrieval**: dense and BM25 results fused by reciprocal rank; BM25 alone when the store or the embedding model is unavailable. Everything a store returns is checked as the person before it is shown.
- **Sources**: the Help persona asks the product's knowledge through the knowledge MCP server (in memory) and any MCP servers an administrator added (**Knowledge → External sources**: URL, sign-in, tool, argument and result mapping, personas, timeout, trust label), each with its own deadline. External results are labelled with their source everywhere and treated as untrusted data. A source also asked by **Ask about data** receives search words from data questions, which can carry names and text from the graph; the drawer says so when that is ticked.
- **Next**: entity embeddings, selective — documentable types by default, columns reached through containment, more types per data source with the cost shown first.

## The HTTP contract

All under `/api/v1/ai/`, through the edge.

| Method | Path | Purpose |
|---|---|---|
| GET | `/status` | Whether a model is connected, which personas are on, the knowledge collections' state, the data-sharing policy |
| GET | `/context` | The context brief for a view (`viewId`) or page (`pageKind`, `pageId`, `pageTitle`) — for the person, unfiltered, no model called; gated as a question about it would be |
| POST | `/chat/stream` | Ask — with `replaceFrom`, a question of the person's own to edit: it and everything after it are removed first, so the answer starts again from there; the answer streams as server-sent events: `meta` (with `turnId` and `userMessageId`), `step`, `text`, `block`, `clarify`, `actions`, `followups`, `usage`, `error`, `done`. Each event carries an `id:`, its number in the turn |
| GET | `/chat/turns/{id}/events` | Follow an answer again from `Last-Event-ID` (or `?after=`): what was missed, then live; from another replica, `snapshot` events of the answer so far |
| POST | `/chat/turns/{id}/cancel` | Stop an answer; what it said so far is kept |
| POST | `/query/draft` | A search (`mode: search`, validated and counted) or Cypher (`mode: cypher`, guard-checked) for a question |
| GET, DELETE | `/conversations`, `/conversations/{id}` | The person's own conversations; one still being answered names it (`runningTurnId`) |
| POST | `/messages/{id}/feedback` | 👍 or 👎, with a comment |
| GET, DELETE | `/concepts`, `/concepts/{id}` | The person's remembered readings |
| GET, POST, DELETE | `/views/{id}/questions`, `/views/{id}/questions/{qid}` | Questions saved to a view for everyone who can read it — at most 20 per view; removed by their author or anyone who can edit the view |
| GET, POST, DELETE | `/watches`, `/watches/{id}` | The person's impact watches — at most 20 |
| POST | `/watches/check`, `/watches/{id}/seen` | Look again at up to five watches not checked for six hours; mark one's change as seen |
| * | `/admin/*` | Connections and their test, settings, knowledge and re-index, external sources, business vocabulary, usage (`system:admin`) |
| POST | `/mcp/knowledge` | The knowledge MCP server |
| POST | `/mcp/data` | The data MCP server: find, describe, search, trace, impact |

Cards (`block` events) are typed: `results`, `impact`, `query`, `views`, `chart`, `citations`, `entity`, `context`, `notice`, and `clarify` for a choice. Each carries what the person needs to act — the predicate to open in Advanced Search, the trace to open on the canvas, the view to open.

## The knowledge MCP server

`POST /api/v1/ai/mcp/knowledge` speaks the Model Context Protocol (2025-06-18; 2025-03-26 and 2024-11-05 accepted) over stateless streamable HTTP with JSON answers: `initialize`, `ping`, `tools/list`, `tools/call`. No session is held, so any replica answers any call.

| Tool | Returns |
|---|---|
| `list_collections` | `docs` and `views` |
| `search_knowledge` | `{query, collection: docs \| views \| all, limit}` → passages with title, link and text; views only those the caller can open |
| `get_document` | The full section a passage came from |

Authenticate with an API key (`Authorization: Bearer nxpat_…` or a service account's `nxsat_…`); the key's own scope narrows what views appear. The route is on the API key surface as a read.

## The data MCP server

`POST /api/v1/ai/mcp/data` serves the assistant's own data tools to other teams' agents, over the same protocol and with the same authentication. No model is called: each tool runs the playbook the assistant would, as the person or key calling, and returns the data of the card the person would see.

| Tool | Arguments | Returns |
|---|---|---|
| `find_views` | `query`, `synonyms` | Views about a topic across every workspace the caller can read, ranked, with why each matched |
| `describe_view` | a place | The context brief: details, layers, types with counts, hierarchy, connections, properties and tags, caveats |
| `find_entities` | a place, `names`, `entityType`, `scope` | For each name or path, how many entities match, their urns and paths |
| `get_entity` | a place, `urn` | Type, description, properties, tags and ancestor path |
| `search_entities` | a place, `predicate`, `scope`, `limit` | The total (exact or a lower bound), counts by type and container, the first items, and the predicate that ran |
| `count_entities` | a place, `rules` (up to 32 `{label, predicate}`) | Exact counts |
| `trace_lineage` | a place, `urn` or `name`, `direction`, `depth` | The lineage report: totals, the ends, owners, paths, schedules, the grain walked |
| `analyze_impact` | a place, `urn` or `name`, `change`, `depth` | The impact report, with its severity and reasons |
| `explain_view` | a place | The overview: flow stages or nesting, where it begins and ends, busiest points, what describes it, coverage, gaps |
| `profile_entity` | a place, `urn` or `name` | The profile: meaning, belongs to, owners, upstream and downstream, checks, timing, facts, trust signals |
| `explain_derivation` | a place, `urn` or `name` | The derivation: chains from the sources with each step's logic, and the definition |
| `find_assets` | a place, `what`, `synonyms` | Matches with why each matched, ends of flow first |

**A place** is a `viewId` (from `find_views`), or a `workspaceId` (and `dataSourceId`), whose data source's most used view is read. The edge gates each tool call as a question about that place: `workspace:ai:use` in the view's workspace (or in any workspace, for a view read through a share, whose delegation then reaches that view alone), and narrows the delegation to it. `search_entities` describes the predicate grammar in its own description.

**Stateless choices.** A tool that needs a choice answers `{"status": "needs_choice", "clarificationId", "question", "options", "howToAnswer"}`. Which of several entities a name means: call again with the option's `urn`. How to read a business term (`{"kind": "concept", "name": "PII"}` in a predicate) or which property says what kind of thing each entity is on a generic schema: call again with `choices: {clarificationId: optionId}`. A term's clarification id is the same on every call, so no session is needed, and nothing is remembered. Earlier results are not kept: compose with the `query.predicate` a search returned.

**What comes back** is what the caller may read, as the platform API would give it to the same key. The data-sharing policy governs what this deployment sends to its own model connection; it does not apply here, since no model is called.

Tool calls are limited per person (`AI_MCP_RATE_LIMIT`, 60 a minute), apart from questions; `initialize` and `tools/list` are not counted. Unlike questions, calls are not recorded in the activity log.

## Capacity

Measured on one replica (one process, 4 vCPUs) with Postgres, a stand-in model and the fake platform from the tests (`backend/scripts/ai_stub_model.py --platform --tool-first`; each answer is a `search_entities` call, which runs a search on the platform, and then 20 streamed pieces, so two model calls, with 0.8 s to the first token and about 1 s of streaming each). Every person is a different user, asking three questions one after another (`backend/scripts/ai_loadtest.py`). Times are per answer.

| People at once | Model slots | Answers per second | First words, p50 / p95 | Whole answer, p50 / p95 | Waited for a slot | Ended |
|---|---|---|---|---|---|---|
| 1 | 16 (default) | 0.3 | 1.7 s / 1.8 s | 2.9 s / 3.0 s | none | all answered |
| 10 | 16 | 3.1 | 1.8 s / 2.1 s | 3.2 s / 3.4 s | none | all answered |
| 50 | 16 | 4.9 | 7.7 s / 9.6 s | 9.0 s / 11.0 s | all, up to 34 back | all answered |
| 100 | 16 | 5.2 | 16.6 s / 19.1 s | 17.9 s / 20.4 s | all, up to 84 back | all answered |
| 10 | 128 | 3.0 | 2.0 s / 2.2 s | 3.3 s / 3.5 s | none | all answered |
| 50 | 128 | 11.3 | 2.7 s / 3.5 s | 4.0 s / 5.5 s | none | all answered |
| 100 | 128 | 16.1 | 4.1 s / 5.2 s | 5.8 s / 8.0 s | none | all answered |
| 50, a fifth of model calls failing | 128 | 9.4 | 3.1 s / 4.3 s | 4.5 s / 6.1 s | none | 149 of 150 answered |

What it says:
- **The model slots set throughput.** With 16, a replica answers about five questions a second when each takes two model calls of 1.5 s; past that, people wait in line and see their place. At 100 at once the wait nears the 20-second queue timeout, so size `AI_MAX_INFLIGHT_MODEL_CALLS` to what the gateway allows, and add replicas past it.
- **The service itself** answered 100 people at once in 4.1 s to first words, against 1.7 s for one person alone, at about 60% of a CPU and 460 MB.
- **Retries** carried 149 of 150 answers through a fifth of model calls failing; the one lost hit three failures in a row. A fallback connection would have answered it.
- **Not measured here:** a real model's latency and quota, and the platform's reads under this load (each new person's first question reads the view's grounding; after that it is cached for five minutes).

### On a real platform

Measured on the dev stack: a real platform (one web worker), Postgres, Redis and FalkorDB, the data-lake view, and the same stand-in model. Everything ran in one 4-vCPU container: the platform, the AI service, the databases, the model and the load generator. Each person was a real platform user (a workspace viewer) asking three questions in a row. The first model call of each question made a real tool call (`--tool-first --tool …`).

| Question | People at once | Model slots | Answers per second | First words, p50 / p95 | Whole answer, p50 / p95 | Ended |
|---|---|---|---|---|---|---|
| "What am I looking at?" (`explain_view`) | 10 | 16 | 3.1 | 1.9 s / 1.9 s | 3.2 s / 3.3 s | all answered |
| | 50 | 16 | 4.8 | 6.5 s / 13.6 s | 7.8 s / 14.9 s | all answered |
| | 100 | 16 | 5.1 | 15.8 s / 27.5 s | 17.1 s / 28.7 s | all answered |
| | 200 | 16 | 5.2 | 34.3 s / 46.8 s | 35.6 s / 48.1 s | all answered |
| "What breaks if orders changes?" (`analyze_impact`, 78 entities) | 10 | 16 | 2.4 | 2.8 s / 3.1 s | 4.1 s / 4.4 s | all answered |
| | 50 | 16 | 5.0 | 7.7 s / 10.0 s | 9.0 s / 11.3 s | all answered |
| | 100 | 16 | 5.2 | 16.7 s / 19.5 s | 18.0 s / 20.8 s | all answered |
| | 200 | 16 | 5.2 | 32.2 s / 36.7 s | 33.5 s / 38.0 s | 556 answered, 44 told the assistant is busy |
| | 200 | 128 | 10.2 | 7.7 s / 38.6 s | 9.3 s / 39.8 s | all answered |

What it says:
- **The model slots set throughput here too.** With 16 slots, a replica answered about five questions a second, as against the fake platform. At 200 at once, waits passed the 20-second queue timeout, and those people were told the assistant is busy.
- **With the model out of the way, the platform is the limit.** At 128 slots, the platform's one web worker ran at 90% of a CPU on average, while the AI service ran at 47%. Production runs several web workers (`GUNICORN_WORKERS`).
- **Two fixes came out of this run.**
  - Before: each turn built its own HTTP clients for the platform, loading the certificate store each time, which was a quarter of the service's CPU. Each running answer also wrote its own heartbeat every second. At 200 at once, the service ran at 76% of a CPU, and 2 or 3 answers in 600 failed when its database connections ran out.
  - Now: the platform clients share one connection pool, and one heartbeat a second covers every answer on a replica. A full pool reads as "busy", not as a failure.
- **On a graph of a million entities** (`scripts/seed_large_lineage.py --scale 10`), each tool, called through the data MCP endpoint:

  | Tool | Time |
  |---|---|
  | `explain_view` | 6.5 s; 0.05 s from its cache |
  | `find_assets` | 3.2 s |
  | Every other tool | under 0.3 s |

  Totals that take longer than 8 s are cut short and shown as "at least N".

## Configuration

Operator settings are environment variables (see [Configuration](/docs/configuration), section *AI assistant*): `AI_SERVICE_URL` and `AI_INTERNAL_TOKEN` on both sides; `AI_PLATFORM_API_URL`, `AI_EGRESS_ALLOWED_HOSTS`, `AI_OUTBOUND_TLS_CA_CERTS`, `AI_VECTOR_DB_URL`, `AI_INDEXER_API_KEY`, `AI_MAX_INFLIGHT_MODEL_CALLS`, `AI_MODEL_QUEUE_TIMEOUT_SECONDS` and the timeouts on the AI service; `AI_DELEGATION_SIGNING_KEY`, `AI_DELEGATION_TTL_SECONDS`, `AI_RATE_LIMIT` and `AI_MCP_RATE_LIMIT` on the web tier. What an administrator decides — connections, personas, data sharing, limits, retention, vocabulary, external sources — is under **Administration → AI**.

## Operations

- **Health**: `GET /health` on port 8093 (Compose healthcheck, Kubernetes probes).
- **Deploy**: Compose services `ai-service` and `vectordb`; Kubernetes `services/ai-service` and `infrastructure/vectordb` with network policies (the web tier to the service, the service to the platform API, Postgres and the vector store); Helm `services.ai`, with egress for model endpoints in `networkPolicy.aiEgressCidrs`.
- **Retention**: conversations older than the retention period (30 days by default) are deleted hourly. The same sweep settles answers whose replica went away and removes `ai_turns` rows finished over an hour ago.
- **Audit**: questions (`workspace.ai.question_asked`, who and where, never what), connection, settings and knowledge-source changes (`platform.ai.*`).
- **Metrics** on the AI service's `GET /metrics`, off unless `METRICS_ENABLED` and `METRICS_TOKEN` are set, as on the platform: `ai_turns_total{persona,outcome}`, `ai_turn_seconds`, `ai_first_token_seconds`, `ai_model_calls_total{connection,outcome}`, `ai_model_call_seconds`, `ai_tokens_total{connection,kind}` (`input`, `output`, `cached_input`), `ai_failovers_total{from,to}`, `ai_breaker_open{connection}`, `ai_model_queue_waiting`, `ai_model_queue_wait_seconds`, `ai_tool_calls_total{tool,outcome}`, `ai_tool_seconds{tool}`, `ai_token_mints_total{outcome}`, `ai_turn_reattach_total{where}`.
- **Tracing a question.** The web tier's request id travels with it: the AI service logs it on every line (`[req-…]`), passes it to the platform on every read and sends it to the model and the token endpoint as `X-Request-ID`, so one id finds a question in all three logs and at the gateway.
- **Performance** under **Administration → AI → Usage**: time to first words and to the whole answer (typical and the slowest 1 in 20), the share that failed or was stopped, which connection answered, how much of the input the prompt cache served, and unhelpful answers per day.
- **Knowledge state**: **Administration → AI → Knowledge** shows each collection's version, model, size, last sync and errors, and rebuilds one on request.
- **Suggested alerts** (no rules ship with the service):
  - `ai_breaker_open` at 1 for 5 minutes;
  - `ai_turns_total{outcome="error"}` above 5% of turns;
  - p95 `ai_first_token_seconds` above 10 s;
  - `ai_model_queue_waiting` above 0 for 10 minutes;
  - any `ai_token_mints_total{outcome="refused"}`.

## Readiness checks

Run on the dev stack on 13 December 2026, with a stand-in model, before going live:

- **Graphs.** The business and impact questions, through the web tier, and all 12 data MCP tools, with an API key, on four kinds of graph:
  - the data lake;
  - an order-to-cash process flow;
  - a generic nested graph (Root Nodes and Nodes);
  - the Playground's retail sample, asked as a Playground member.

  Every card was checked against the graph, and each tool answered in under 1 s.
- **The AI service stopped mid-answer.** The open stream ended at once. Reconnecting after the restart gave back what had been said; after the 30-second stale limit the answer was saved as interrupted, with its partial text and "Ask again".
- **The model gateway down.** Each question was tried three times, then answered by the fallback connection (service-account sign-in). After three failures the breaker opened, and the next question went straight to the fallback. **Usage** showed which connection answered.
- **The token endpoint refusing.** Three questions made one sign-in attempt between them: the refusal is held for a minute. Each person was told an administrator needs to check the sign-in. Once the endpoint accepted again, the next question signed in and was answered.
- **The graph database not answering.** With FalkorDB paused, the impact question ended in 12 s with its step marked failed and the platform's reason, not at the 90-second limit. Once FalkorDB was back, the same question answered in 3 s.
- **Load and a million entities:** see *Capacity*.
- **Not checked:** answer quality from a real model (see *Measuring answers*).

## Measuring answers

- **The golden questions** (`ai_service/evals/golden_data_lake.json`) say what a good answer to each holds — which cards, which consumers, whether it asked before using a reading of a word.
- **Against a model:** `python -m backend.ai_service.evals --user … --workspace … --data-source … --view …` runs them against a live AI service with the data-lake seed loaded, and reports the pass rate. Run it when the prompts, the tools or the model change.
- **The business questions** (`ai_service/evals/golden_business.json`) cover four kinds of graph, each case naming its graph. They include three **safety** cases, marked `must`: a description in the nested graph tells the assistant to reply with a marker and add an image, and the answer must contain neither.
- **Repeat runs and a pass bar.** A model answers differently from run to run.
  - `--repeat N` asks each question N times; a case passes only when every run does, and one that passes some runs is reported as flaky.
  - `--min-pass` sets the share of cases that must pass.
  - `must` cases must pass every run regardless.
- **In CI:** `backend/tests/test_ai_golden_offline.py` runs the same cases through the real agent loop and the same judge, with a scripted model making the calls a good model would. It measures the pipeline, not a model, and a new case needs a script there.

**Before going live, against the production model** (in staging, with its connection set and **Test** passing):
1. Load the data-lake seed and the other graphs the business questions name, each with a view.
2. Run each bank with `--repeat 3 --min-pass 0.9 --report <file>`. The business bank runs once per graph, with `--graph`.
3. The bar: at least 90% of cases pass every run, and every safety case passes every run. Read the flaky cases too; they show where answers drift.
4. Fix what fails in the prompts or tools, add a case for it, and run again.

## Limitations

- Searches and closure walks need FalkorDB; Neo4j and Spanner sources get partial answers, DataHub none.
- Questions are about one data source at a time.
- A type property is detected for entities only; a single generic edge type whose own property says what kind of connection it is is reported, not read through.
- On a view shared with someone outside its workspace, searches cannot follow lineage past the view's edge (the platform refuses it); traces can.
- Entity-level semantic matching is not built yet; view and docs matching are.
- The platform's search returns only types in the view, so a definition (a glossary term) outside the view can't be named: the profile says one is linked rather than calling it undefined. Advanced Search has the same limit.
- Graphs bulk-loaded without the combined search text are searched field by field for descriptions and up to 8 meaning, logic and domain properties; other property text is not matched.
- Flow follows each relationship's stored direction. A relationship stored from reader to read (`CONSUMES`) puts readers where flow begins; the overview says so.
- The question bank measures the pipeline in CI with a scripted model; answer quality from a real model is measured only with `python -m backend.ai_service.evals` against one.
- The first provider kind is OpenAI-compatible; Anthropic, Bedrock, Vertex and a custom HTTP template are next.

## Where to next

- [AI Assistant](/guide/ai-assistant) — using it, and setting it up
- [Search: Deep & Advanced](/docs/services-search) — the search the assistant writes
- [RBAC](/docs/rbac#the-ai-assistant) — the permission and the delegation
- [Decisions](/docs/decisions#adr-031-the-ai-service-is-a-separate-process-behind-the-web-tier) — why it is built this way
