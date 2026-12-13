# AI Assistant

*For everyone who reads views, and for administrators who set the assistant up.*

The assistant answers questions about your data in plain language — what feeds what, what breaks if something changes, which tables hold personal data, which views cover a subject — and about using {brand} itself. It writes searches for you, shows its working, and asks rather than guesses when your words could mean more than one thing. It reads only what you can read, and never changes anything.

> **Note:** The assistant is off until an administrator turns on **AI assistant** under **Administration → Features** and connects an AI model under **Administration → AI**. See [For administrators](#for-administrators).

---

## Get started in 2 minutes

1. Open a View and choose the assistant bubble in the bottom-right corner, press **⌘J** / **Ctrl+J**, or choose the assistant button in the top bar. The panel opens beside the page, already knowing which view you're on.
2. Ask: *What breaks if `customers` is removed?*
3. Watch **How I got this** — each step the assistant takes, as it takes it.
4. Read the answer and its report card. **Open the trace** shows it on the canvas; **Open in Advanced Search** gives you the exact search to keep.
5. Click a follow-up chip — *Who owns the affected assets?* — or type your own: *only the dashboards*.

---

## Open it from anywhere

The assistant bubble sits in the bottom-right corner of every page, above the canvas's own controls. Hover it to see what it will ask about — *Ask about Supply chain*. It hides while the panel is open; a dot on it means an answer finished while the panel was closed. **⌘J** / **Ctrl+J** and the top-bar button work everywhere too, including the guide and docs when you're signed in.

---

## What it knows about where you are

The **context chip** at the top of the panel names what the assistant is looking at. Choose it to see **What I know** — everything the assistant has to go on before you ask:

| On | It knows |
|---|---|
| A view | Its name, description, workspace and data source, semantic layer and layout; its layers in order; the types it holds with how many are in the view and in the whole data source, and how they nest (*Platform › Schema › Table › Column*); every kind of connection — hierarchy, lineage or other — with its direction and how many there are; which properties and tags its entities carry; and anything that limits answers there |
| A workspace | Its description and data sources |
| A data source or Explorer | The data source, read through its most used view |
| A semantic layer | Its types, how they nest, its connections, and which data sources use it |
| A guide or docs page | The page and its sections — the panel opens on **Help** there |

Ask *What do you know about this view?* or *Explain the hierarchy* and the assistant shows the same card in the conversation. Starter questions follow what the view holds — its layers, its lineage, its owners.

---

## Two ways to ask

The switch at the top of the panel chooses who answers:

| | **Ask about data** | **Help** |
|---|---|---|
| Answers | Questions about your views, lineage and data | Questions about using {brand} |
| From | The views and data sources you can read, as you | The documentation and user guide, and knowledge sources your administrator added |
| Shows | Results, impact reports, searches, view suggestions | Steps, with links to the exact section they come from |

The **context chip** says what the assistant is looking at — *View Supply chain · 2 selected*. Remove it to ask about anything you can access.

An answer keeps being made if your connection drops. The panel shows *Reconnecting* and picks it up where it was. You can also open another conversation and come back: the answer will be there, finished or still arriving. **Stop** ends it; what it said so far is kept.

---

## Asking about data

| You ask | You get |
|---|---|
| *What are the downstream consumers of suppliers?* | A lineage report: everything it feeds, by type and container, ending in the dashboards and reports that use it |
| *If first_name in customers is dropped, who is affected, why and when?* | An **impact report** — below |
| *Which tables hold PII?* | A results card, after the assistant confirms what PII means in this data source |
| *Do any of those feed my datasets in Finance?* | The earlier results, narrowed — "those" always means the last results |
| *Where does revenue_daily come from?* | Its upstream lineage, back to the sources and the jobs on the way |
| *Do we have views about supply-chain failures?* | View cards, across every workspace you can read, with **Open** |
| *Write the search for datasets owned by finance that feed a dashboard* | A query card — the search in the query language, with how many it finds |
| *Write Cypher for the ten largest tables* | Cypher, checked to be read-only, to open in the **Cypher** tab and run yourself |

Right-click an entity on the canvas and choose **What breaks if this changes?**, or choose **Ask about this** in its drawer, to ask about it directly.

### Questions a business person can ask

These work on any kind of graph: data lineage, revenue and business flows, process flows, or a generic graph where everything is a *Node*. The assistant reads what part each connection and property plays, and uses your graph's own words.

| You ask | You get |
|---|---|
| *What am I looking at?* | An **overview** of the view: what it's for; how things flow, kind by kind, or how they nest when nothing flows; where it begins and what it produces; its busiest points; the terms, domains and checks that describe it; and how complete it is: how many have a description, an owner, a check, a schedule or recorded logic |
| *Tell me about win_rate* · *Can I trust the revenue dashboard?* · *Who owns customers?* | A **profile**: what it means, what it belongs to, who owns it, where it comes from, what uses it, what checks it, when it runs, and the facts it records. **Can it be trusted** gives each signal (documented, defined, owned, checked, scheduled, flow known) with its evidence. There is no single score |
| *How is net revenue calculated?* · *Where does this number come from?* | A **derivation**: the chain from the sources to it, with each step's formula, transformation or rule as recorded, and its business definition. If it sits on a dashboard and has no lineage of its own, the assistant follows the dashboard |
| *Where do I find churn?* · *Which report shows order cycle time?* | Matches by name, description, definition, formula or linked term, each saying **why** it matched. **Ready to use** lists what people use, the dashboards, reports and other ends of flow, before **Also matches** |
| *What were sales last month?* | The graph holds metadata, not the figures, and the assistant says so. It then shows where the figure lives and offers to explain how it's calculated or whether it can be trusted |

With one entity selected, *What am I looking at?* profiles that entity. What the graph doesn't record is said plainly: *Nothing here records an owner* is an answer, not a gap in the assistant.

**What the assistant reads.**
- **Properties by their meaning.** Names like *owner*, *steward*, *domain*, *department*, *formula*, *definition*, *SLA* or *schedule* are recognised. So are the names your semantic layer gives its fields: a field called *Data steward*, or one typed as a user, is an owner. Cards show the semantic layer's field names.
- **Links.** A link to a glossary term or policy says what something means. A link to a domain or department says what it belongs to. A link to a test or check says what checks it. So do domain-like properties, on the entity or its nearest container.

### Reading an impact report

| Part | Tells you |
|---|---|
| **Severity** | High, medium or low, with the reasons — consumers reached, how much is affected, certified or critical assets. A guide, not a verdict |
| **Affected** | How many entities, by type, exactly — or *at least* when the data source is too large to count in time |
| **Consumers** | The dashboards, reports and models at the end of the line, and how many steps away |
| **Owners to tell** | The owners recorded on the affected assets or their containers. *No owner is recorded* when there are none |
| **Why** | The path from what changes to each consumer, with what each step records about the transformation |
| **When** | The schedules of the jobs on the way — *the first job that reads it runs daily at 04:00 UTC* — when the metadata has them |
| **Notes** | Whether the answer used physical lineage (exact) or rolled-up lineage (faster, approximate), and anything cut short. When a relationship such as *Consumes* is recorded from the reader to what it reads, the report says that dashboards or jobs may be missing |

### When the assistant asks you

Words such as *PII*, *owner*, *updated* or *ingested* are recorded differently in every catalogue. When yours could mean more than one thing, the assistant shows what it found, with how many entities each holds:

> There's nothing called "PII" in this data source. Which of these means PII here?
> ○ Tag "pii" — on 312 columns  ○ personal_data is true — on 290 columns  ○ Either of these — 340 columns

Pick one. Tick **Remember for this data source** and it will not ask you again; administrators can make a reading everyone's under **Business vocabulary**. Your remembered readings are listed — and can be forgotten — from the panel's menu.

### Data sources with generic schemas

Some data sources keep everything under one type — every entity is a *Node* — and say what each one is in a property, such as `kind = table`. The assistant notices this and says so in **What I know**. The first time you ask about a kind of thing — *How many tables are there?* — it asks which property says what kind of thing each entity is, showing what each candidate holds:

> Everything here is a ‘Node’. Which property says what kind of thing each one is?
> ○ The property “kind” — table 300 · column 150 · dashboard 30 · job 20

Pick one and tick **Remember for this data source**. From then on *tables*, *dashboards* and *jobs* mean exactly that, results are grouped by them, and impact reports name them. *What am I looking at?* then shows how the kinds flow (*Tables → Jobs → Dashboards*), or how they nest under the root nodes when nothing flows, read from the data itself. Administrators can make the reading everyone's under **Business vocabulary**. **What I know** also says when nothing is recorded as hierarchy, nothing as lineage, or no semantic layer is assigned — so you know which questions can't be answered yet.

### Views shared with you

You can ask about a view someone shared with you, or one visible across the organisation, even if you're not a member of its workspace. The assistant reads only that view: searches stay inside it and can't follow lineage past its edge, though traces still can. **What I know** says so.

### Follow-ups

Every result is remembered for the conversation. *Those*, *these* and *of them* mean the last results, however many there are, and the assistant adds your new condition to the search that produced them rather than to a list — so the answer stays exact.

### Charts

Ask *How many tables are there in each schema?* or *Break the columns down by tag* and the answer comes as a bar chart: counts by type, by container or by a property's values, largest first, with the rest folded into *Other* past twelve bars. **Table** shows the same numbers with each one's share, **Copy** puts them on your clipboard to paste into a spreadsheet, and **Open in Advanced Search** gives you the search behind them.

### On the canvas

- **Highlight on canvas**, on an impact report, lights up what it names on the open view — the target, the path and the consumers. A pill above the canvas says the assistant did it; **Clear** removes it. From another page, **Highlight in the view** opens the view first.
- Select entities on the canvas and choose **Ask AI** in the selection bar: the assistant opens knowing what you selected — *What do these have in common?*
- Right-click an entity for **What breaks if this changes?**, or choose **Ask about this** in its drawer.

### Naming things with @

Type **@** in the question box to name an entity in this data source or a view, from a list that follows what you type. The assistant is told exactly which one you meant — no guessing between two `customers` tables. Up to five per question.

### Edit a question, or answer again

Hover a question you asked and choose **Edit question** (the pencil). **Save & send** replaces its answer, and everything after it, with a new one. **Answer again** under the latest answer asks the same question again.

### Saved questions

Hover a question and choose **Save to this view** (the bookmark) to keep it with the view for everyone who can read it — *Which dashboards depend on this view's tables?* They're listed under **Saved for this view** when the panel opens on that view. Choosing one asks it again, as you: each reader gets an answer from what they can read, never from what the person who saved it could. Whoever saved a question, or anyone who can edit the view, can remove it. A view keeps up to 20.

### Watching an impact

**Watch** on an impact report keeps an eye on what that change would reach. When the downstream lineage gains or loses something, the assistant bubble shows a count, and the panel lists it under **Changed since you looked** — *2 new, 1 gone* — with a question that explains the change. Watches are looked at again when you open {brand}, at most every six hours each, with your own access; nothing runs while you're away. Choose **Watching** to stop. You can watch up to 20.

### In more than one tab

The panel keeps your tabs together: an answer started in one tab can be followed in another showing the same conversation, and a conversation deleted in one closes in the others.

---

## Help

Ask how to do something: *How do I share a view with a team?*, *Why can't I edit this view?*, *What is a data source?* Answers come with numbered citations; each opens the guide at the section it came from. When the docs don't answer, the assistant says so and gives your support contact. If a feature is switched off in your deployment, it tells you.

---

## In Advanced Search

- **Ask AI** — when **Ask in plain words** can't place your words, **Ask AI** writes the search instead. It reads back what it understood and how many it finds before anything changes, marked *AI-drafted*, with any assumptions. **Enter** applies it; it is then an ordinary search you can edit, save and share.
- **Draft with AI** in the **Cypher** tab writes read-only Cypher for your question. Review it, then press **Run** — the assistant never runs Cypher itself.

**Ask in plain words** stays rule-based and sends nothing anywhere; only **Ask AI** and **Draft with AI** use the AI service.

---

## What is sent, and what is kept

- Your question, and the names, types — and, if your administrator allows, descriptions and property values — of what the answer needs, are sent to the AI model your administrator connected. Nothing you cannot read is ever sent: the assistant reads as you.
- Once you confirm which property says what kind of thing each entity is, its values (*table*, *dashboard*…) are sent as type names, like other type names, whatever the sample-values setting. Until then they follow that setting.
- **What I know** shows you everything the assistant can read about the page; its footer says which of it the model is sent.
- The assistant never changes anything. It cannot: it reads with a read-only pass that expires within minutes.
- Conversations are kept for you only, for 30 days unless your administrator chose otherwise. Delete one from the history menu at any time.
- The activity log records *that* you asked, and where — never what.

---

## For administrators

### Turn it on

1. **Administration → Features → AI assistant**: on. (It is a security switch: off if its value can't be read.)
2. **Administration → AI → Connections → Add connection**, and **Test connection**.
3. **Administration → AI → Assistant**: choose the connection for answers, and for embeddings if you want matching by meaning.

Who may use it is the `workspace:ai:use` permission, which every role that reads data sources has; remove it from a role under **Administration → Permissions** to withhold it.

### Connecting a model

Any endpoint that speaks the OpenAI Chat Completions API works: OpenAI, Azure OpenAI, vLLM, Ollama, LiteLLM and most corporate gateways.

| Your endpoint signs in with | Choose | You give |
|---|---|---|
| A key in a header | **API key** | The key; the header (`Authorization`, or `api-key` for Azure) and prefix (`Bearer`, or none) |
| A fixed token | **Bearer token** | The token |
| A username and password, on every call | **Basic** | Both |
| OAuth client credentials | **OAuth client credentials** | Token URL, client id and secret, scope, audience |
| A token you mint first — a username and password, or a custom request | **Token mint** | The token URL, the body (with `{{username}}`, `{{password}}`, `{{clientId}}`, `{{clientSecret}}`), where the token is in the answer (`access_token`, `data.token`…), when it expires, and the header to send it in |

For **Azure OpenAI**, the **Azure** preset sets the path `/openai/deployments/{model}/chat/completions` and the `api-version` query parameter; the model names are your deployment names. Secrets are stored encrypted and never shown again; leave a secret's field as it is to keep it.

**Test connection** checks that it signs in (for a token method: how long the token lives and when it is renewed), that it answers, that it can call tools (if not, the assistant uses a strict JSON protocol with it instead), and that it can embed.

#### Signing in as a service account

When your gateway wants a short-lived bearer token from your identity provider in exchange for a service account's username and password, choose **Token from a sign-in endpoint**:

1. **Token URL**: where the token is requested, for example `https://login.example.com/oauth2/token`.
2. **Username**: the service account. **Password**: its password.
3. **Request body**: for an OAuth password grant, set **Body format** to *Form* and the body to `{"grant_type": "password", "username": "{{username}}", "password": "{{password}}", "client_id": "{{clientId}}", "scope": "llm"}`. For a custom endpoint, write the body it expects.
4. **The token is**: in the JSON answer (at `access_token` by default), the whole answer, or a response header such as `X-Auth-Token`.
5. **Lifetime in the answer**: `expires_in` by default. Seconds to live, a Unix time and an ISO date all work. With none, a JWT's own expiry is used, then **Default lifetime**.

The token is fetched once and shared by every question until 80% of its life has passed, then renewed. If the endpoint refuses the password, the refusal is remembered for a minute, so a wrong or expired password costs one failed login a minute rather than one per question, and won't lock the account. **Test connection** shows the endpoint's reason, for example *invalid_grant — Password expired*. Saving the connection, or testing it, tries again at once.

If the gateway or the identity provider asks for a client certificate (mutual TLS), open **Client certificate** under any sign-in method and paste the certificate and its private key in PEM.

#### Which connection does what

Under **Assistant → Which connection does what**:

- **Chat** answers questions.
- **Fast jobs** drafts searches in Advanced Search and summarises long conversations, so the model keeps their gist without being sent every message. A cheaper model is usually enough; with none, the chat connection does these.
- **Fallback** answers when the chat connection can't be reached, times out or is rate limited. People see *Corp gateway didn't answer, so this answer comes from Backup gateway* on those answers. After three such failures in a row the chat connection is skipped for 30 seconds. A refused sign-in never falls back: fix the sign-in. Pick a connection on a different endpoint or region, or it fails at the same time.
- **Embeddings** finds guide pages and views by meaning.

> **Tip:** An endpoint on your private network must be allowed by an operator first: they list its `host:port` in `AI_EGRESS_ALLOWED_HOSTS`. Cloud metadata and loopback addresses are never reachable.

### Data sharing and limits

Under **Assistant**:

- **Data sharing** — whether descriptions, property values and sample values may be sent to the model; how many result rows it sees (the person always sees them all); patterns to redact from everything sent, such as email addresses.
- **Limits** — tool calls per answer, tokens per person per day, answers running at once per person.
- **Retention** — how many days conversations are kept.

### Knowledge

Under **Knowledge**:

- **Collections** — the docs and the views catalogue, embedded for matching by meaning when an embedding connection is set and the vector store is configured. Each shows its model, size and last sync; **Re-index** rebuilds one. Without embeddings, matching is by keyword.
- **The views catalogue** needs a read-only service account's API key (`AI_INDEXER_API_KEY`, set by an operator) to list views. Private views are never embedded.
- **External sources** — MCP servers your teams host (a wiki, a runbook store). Give the URL, how to sign in, the tool to call, and how its arguments and results map. Their answers are labelled with the source's name and trust label wherever they appear. Tick **Ask about data** only for a source you'd trust with your graph's names and text: questions about data send it search words, which can include them.

### Business vocabulary

What a word means in a data source — *PII is the tag pii*. People's remembered readings are listed by data source; **Make it everyone's** promotes one to the whole workspace, and **Remove** forgets it.

### Usage and feedback

- **Questions and tokens** per day.
- **How answers went**: how soon the first words came and how long whole answers took (typical, and the slowest 1 in 20), the share that failed or were stopped, which connection answered — the fallback appearing here means the chat connection had trouble — and how much of what was sent the endpoint's prompt cache served.
- **What people thought**: 👍 and 👎, unhelpful answers per day, and the latest 👎 with their comments — the questions the docs or the metadata do not answer yet.

---

## For other teams' agents: the MCP endpoints

Agents can use {brand} over the Model Context Protocol, with an [API key](/guide/api-keys) that has read access, or a service account's. Point an MCP client at the URL with the key as a bearer token. There are two endpoints.

**Knowledge** (`/api/v1/ai/mcp/knowledge`): search the documentation and the views the key can read.

```bash
curl -s https://your-host/api/v1/ai/mcp/knowledge \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call",
       "params":{"name":"search_knowledge","arguments":{"query":"share a view","collection":"docs"}}}'
```

Tools: `list_collections`, `search_knowledge` and `get_document`.

**Data** (`/api/v1/ai/mcp/data`): the assistant's own tools, without the assistant. An agent finds a view, learns what it holds, then searches, traces or analyses impact inside it, and gets back what your cards would show: counts, items, paths, owners, schedules. No model is called.

```bash
curl -s https://your-host/api/v1/ai/mcp/data \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call",
       "params":{"name":"analyze_impact","arguments":{"viewId":"VIEW_ID","name":"customers/first_name"}}}'
```

Tools: `find_views`, `describe_view`, `find_entities`, `get_entity`, `search_entities`, `count_entities`, `trace_lineage`, `analyze_impact`, `explain_view`, `profile_entity`, `explain_derivation` and `find_assets`. Each data tool takes the `viewId` it works in.

- **When it needs a choice** (a name that matches several entities, or a business term such as PII), it answers `needs_choice` with the options and says how to answer: call again with the chosen `urn`, or with `choices`. Nothing is remembered between calls.
- **What it reads** is what the key may read. A view shared with you can be used too, and nothing past its edge.
- **Limits.** Tool calls are limited to 60 a minute per person, apart from your questions to the assistant.

---

## Troubleshooting

| You see | Why | What to do |
|---|---|---|
| *No AI model is connected yet* | No connection is chosen for answers | An administrator chooses one under **Administration → AI → Assistant** |
| *The AI connection's sign-in was refused* | The endpoint rejected the credentials | **Test connection**; rotate the secret |
| *…may not reach* | The endpoint is on a private network not allowed, or plain http in production | An operator adds it to `AI_EGRESS_ALLOWED_HOSTS`; use https |
| *You have used today's assistant budget* | The daily token limit per person | Wait until midnight UTC, or an administrator raises it |
| *Waiting for a free model slot — number 3 in line* | Many people are asking at once, and this service makes only so many model calls at a time | The answer starts when its turn comes. If it is common, an operator raises `AI_MAX_INFLIGHT_MODEL_CALLS` or adds replicas |
| *Many questions are being answered right now* | The wait for a model slot passed 20 seconds | Ask again in a minute |
| *…didn't answer, so this answer comes from…* | The chat connection failed, and the fallback answered | Nothing, for you. An administrator checks the chat connection with **Test connection** |
| *You already have answers on the way* | You have as many answers running as the limit allows, in any tab | Wait for one to finish, or stop one |
| *The answer stopped before it finished* | The connection was lost for over a minute, or the service making the answer went away | What arrived is kept; ask again |
| Counts say *at least* | The data source was too large to count in time | The rest of the answer stands; narrow the question for an exact count |
| No owners or schedules in a report | The metadata doesn't record them | Add `owner` and schedule properties at ingestion |
| A Neo4j or Spanner source gives partial answers | Search and closure walks need FalkorDB | — |

---

## Where to next

- [Advanced Search](/guide/advanced-search) — the search the assistant writes, and how to keep it
- [Reading Lineage](/guide/reading-lineage) — what the trace shows
- [Feature Switches](/guide/feature-switches) — the **AI assistant** switch
- [API Keys](/guide/api-keys) — for the MCP endpoints
