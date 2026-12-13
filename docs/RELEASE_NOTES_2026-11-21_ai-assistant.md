# An assistant that reads your lineage as you do, and asks before it guesses — 2026-11-21

People asked for one thing in many forms: *let me ask my lineage questions in plain words*.

- "What are the downstream consumers of the *suppliers* dataset, and what breaks if it is removed?"
- "If `first_name` in table A is dropped, who is affected, why, and when?"
- "Which tables hold PII, and were any of them updated last week?" — then "do any of those feed my
  datasets in domain A?"
- "Do we have views about supply-chain failures?"
- "How do I share a view?"
- And from other teams: "let our agents read your knowledge."

The platform already had the hard parts: a validated, view-scoped search language, a lineage walk
that pages through millions of edges, rolled-up lineage for breadth, a property catalogue, and
deny-by-default API keys. This release puts an assistant on top of them, rather than beside them.

> **Operator action:** a migration runs with the upgrade (`20261121_1000_ai_assistant`), and two
> services are new: `ai-service` and `vectordb`. Nothing reaches a model until an administrator
> turns on **AI assistant** and connects one. See [§4](#4-rollout).

Companions:

* [`guide/AI_ASSISTANT.md`](guide/AI_ASSISTANT.md) — the user and administrator guide.
* [`services/AI.md`](services/AI.md) — how it is built, what it answers reliably, the contract.
* [`DECISIONS.md`](DECISIONS.md) — ADR-031, ADR-032, ADR-033.
* [`CONFIGURATION.md`](CONFIGURATION.md) — every new setting, section *AI assistant*.

---

## 1. What it does

- **Ask about data** — answers from the views and data sources the person can read, as cards:
  results (counts by type and container), impact and provenance reports, searches, view
  suggestions. Every answer shows *How I got this*.
- **Help** — answers about using the product from the docs and user guide, with citations that
  open the exact section; plus any knowledge sources an administrator connects over MCP.
- **Ask AI** in Advanced Search and **Draft with AI** in the Cypher tab.
- **Administration → AI** — connections, data sharing, limits, retention, knowledge, vocabulary,
  usage.
- **Knowledge MCP** — `POST /api/v1/ai/mcp/knowledge` for other teams' agents.
- **Data MCP** — `POST /api/v1/ai/mcp/data`: find, describe, search, count, trace and impact for
  other teams' agents, read as the caller, with no model in the loop.
- **Everywhere, already in context** — a copilot bubble on every page and ⌘J, the guide included.
  The panel knows the view or page you're on; **What I know** shows its details, layers, types and
  how they nest, every kind of connection, what its entities carry and what limits answers there.
- **Generic schemas** — when everything is a `Node` and a property such as `kind` says what each one
  is, the assistant finds it, asks once, remembers it, and from then on "tables" means tables.
- **Answers that outlive the connection** — a dropped connection reconnects and picks the answer up
  where it was, from any replica; **Stop** works from anywhere; a replica that goes away leaves its
  answer marked interrupted, not lost.
- **Steady under load** — a limit on model calls in flight per replica, with people told their place
  in line; retries; a fallback connection behind a circuit breaker; the fast connection for drafts
  and summaries; long conversations summarised; metrics, and one request id from the browser to the
  model gateway. Measured: one replica answered 100 people at once (see `services/AI.md`, *Capacity*).
- **Service accounts at the gateway** — token-mint sign-in with a username and password, held back
  for a minute after a refusal so a wrong password costs one failed login, not one per question;
  expiry read from seconds, epoch, ISO times or the token itself; tokens from JSON, text or a
  header; client certificates (mTLS) for every sign-in method.
- **Answers for business people, on any graph** — *What am I looking at?*, *Tell me about / can I
  trust X?*, *How is X calculated?* and *Where do I find X?*, each with its own card. They read what
  part each connection and property plays (and the semantic layer's own field names), not type
  names, so they work on data lineage, revenue and process graphs and on generic nested Nodes.
  Questions about figures get a plain "the graph holds metadata" and where the figure lives.
- **With the canvas, and kept** — impact reports highlight on the open view; **Ask AI** on a
  selection; charts; @-mentions; edit a question or answer it again; questions saved to a view for
  all its readers, each run with their own access; impact watches that say what changed.

## 2. How accuracy is protected

1. **Structured, validated queries.** The model writes the platform's own search predicates; each
   is validated by the platform's model (an unknown field is an error, never silently dropped) and
   counted before anyone sees it. Cypher is guard-checked and run only by the person.
2. **Deterministic playbooks** for impact and provenance: the same question gets the same report.
3. **Asking, not guessing.** A business term is matched against the data with counts; one exact,
   unambiguous match is used and said; anything else is a choice for the person, remembered if
   they wish. The same holds for which property says what kind of thing an entity is, in a source
   with a generic schema — and no part of an answer relies on what types are called.
4. **Exact counts at any size.** A walk cut at its node budget is followed by an exact count
   from a search walked from the target; rolled-up lineage gives the breadth, and the report says
   which grain each number came from.
5. **No invented metadata.** No owner, schedule or transformation appears that the metadata does
   not record, and the report says when it records none.

## 3. How access is protected

- The assistant has **no data access of its own**. Every read goes back through the platform API
  with a **read-only delegation** minted per request (ADR-032): the API key surface, the resource
  fence, the person's live claims, views and data `read` only. Refused on writes, on native
  queries, after the session ends, when the switch is off; never wider than an API key it came
  with.
- A view **shared with you** from a workspace you're not in can be asked about; the delegation then
  reaches that view alone.
- Every outbound call is held to the shared **network guard**: no loopback or cloud metadata, no
  private host an operator has not listed, no plain http in production, no redirects.
- **Data sharing** under Administration → AI decides whether descriptions, property values and
  sample values may reach the model, how many rows, and what is redacted.
- The **activity log** records that a question was asked and where — never its text.

## 4. Rollout

1. Upgrade (`20261121_1000_ai_assistant` adds the `ai_*` tables and grants `workspace:ai:use` to
   every role that reads data sources; `20261212_1000_merge_ai` grants it to the Playground member;
   `20261213_1000_ai_durable_turns`, `20261213_1100_ai_resilience` and
   `20261213_1200_ai_saved_watches` add answers in progress, the fallback connection and
   performance columns, saved questions and impact watches).
2. Deploy `ai-service` and `vectordb` (Compose services; Kubernetes `services/ai-service` and
   `infrastructure/vectordb`; Helm `services.ai`). Or point `AI_VECTOR_DB_URL` at a managed
   Postgres with pgvector, or leave it unset for keyword-only retrieval.
3. Set `AI_INTERNAL_TOKEN` to the same value on viz-service and ai-service (generated by
   `deploy/k8s/deploy.sh setup`; required with `ENV=production`).
4. For a model on your private network, list its `host:port` in `AI_EGRESS_ALLOWED_HOSTS`; in Helm,
   allow its range in `networkPolicy.aiEgressCidrs`.
5. Optional: create a read-only service account and set its key as `AI_INDEXER_API_KEY` to embed
   the views catalogue.
6. In the app: **Administration → Features → AI assistant** on; **Administration → AI →
   Connections**, add and **Test**; **Assistant**, choose it.

## 5. Verification

- `GET /health` on the AI service answers `healthy`.
- **Test connection** reports *answer*, *tools* and (with an embedding model) *embeddings*.
- **Knowledge** shows `docs` ready (or lexical) and, with the service account, `views` ready.
- Ask *How do I share a view?* in **Help** — a cited answer. Ask *What breaks if … is removed?* on a
  view — an impact report.
- On a view, ask *What am I looking at?* (an overview), *Can I trust …?* on one of its assets (a
  profile with trust signals), and *Where do I find …?* (matches with why each matched).
- Backend tests: every `test_ai_*.py`, all required in CI — among them `test_ai_golden_offline.py`,
  which runs the golden questions through the real agent loop and the eval's judge with a scripted
  model, so a change that breaks what they expect fails the build.
- With a model connected: `python -m backend.ai_service.evals` against a running AI service and the
  data-lake seed measures the answers themselves.

## 6. Not in this release

- Provider kinds beyond OpenAI-compatible (Anthropic, Bedrock, Vertex, a custom HTTP template).
- Entity-level semantic matching (designed: selective by type, opted in per data source).
- Reading a generic edge type's own "kind" property; lineage-following searches on views shared
  from outside your workspaces.
- Questions across several data sources at once; Neo4j and Spanner closure walks.
- Following a relationship stored from reader to read (`CONSUMES`) in the direction data flows: a
  separate change to the platform's lineage.
