# Feature Switches

*For Administrators.* Turn whole capabilities on or off for everyone in your
deployment — editing, tracing, exports, sign-up, Analytics and more — and know
who will notice before you do. This page shows you how to change a switch
safely, then describes all 48 switches on **Administration → Features**.

> **Before you start:** You need the **Super admin** role (the `system:admin`
> permission). Nobody else sees **Features** under **Administration**, and the
> server refuses changes from anyone else.

![Administration → Features: the This deployment summary bar across the top, the switch list grouped by category on the left, and Version control selected in the right-hand pane showing What changes](/docs-assets/guide/feature-switches-list.png)

```mermaid
flowchart LR
  A["Select a switch"] --> B["Read the right-hand pane"]
  B --> C{"Turning it off?"}
  C -->|"No"| H{"Says what turning it on means?"}
  H -->|"No"| D["Saved at once"]
  H -->|"Yes"| I["Turn on … dialog"]
  I --> J["Turn on for everyone"]
  J --> D
  C -->|"Yes"| E["Turn off … dialog"]
  E --> F["Turn off for everyone"]
  F --> D
  D --> G["Undo for 8 seconds"]
```

---

## Change a switch

1. In the sidebar, select **Administration**, then **Features** (under
   **System**). The **Features** page opens. At the top, **This deployment**
   says how many features are available to your users — for example
   **21 of 34 features available to your users** on a deployment where nothing
   has been changed.
2. Find the switch in the list on the left. Switches are grouped by category;
   to filter them, type in **Search features…**.
3. Select the switch's name. The right-hand pane explains it: what it does,
   **What changes** (**When it's on** and **When it's off**, with the one in
   force marked **right now**), **Still works when it's off**, **Worth
   knowing** and, for some switches, **Only works while these are on**. A
   switch with a page in these docs has a **Read more** link under its
   description.
4. Use the toggle in the switch's row, or the one at the top of the right-hand
   pane.
   - Turning a switch **on** saves straight away — unless the switch says what
     turning it on means, as **Graph residency** does: then the **Turn on
     <name>?** dialog opens first, with **What turning it on means** and
     **Read more**. Select **Turn on for everyone**, or **Keep it off** to back
     out.
   - Turning a switch **off** opens the **Turn off <name>?** dialog first.
5. If the dialog opened, read it, then select **Turn off for everyone** — or
   **Keep it on** to back out. The dialog shows **What your users lose**,
   **This also stops** (switches that depend on this one), **In your estate,
   right now** (a count of what it touches, or *We can't measure this one*
   where no honest count exists) and **Still works**.
6. Check the result. A notification says, for example, **Version control —
   turned off**, with **Undo** for 8 seconds. The pane now reads **Turned off
   for everyone**, and under the switch: *Turned off by <your name> · <time>*.

**View modes** is a list rather than an on/off switch: under **Which ones
people can use**, select a layout to withdraw it or bring it back. At least
one must stay available, and the row shows how many are on (for example
**3 of 4**).

> **If you don't see Features under Administration:** your account doesn't
> hold the Super admin role. Ask a Super admin to make the change, or to grant
> you the role in [Users & Access](/guide/users-access).

> **Note:** An **Early access** notice may sit at the top of the page. Its
> default text says some options aren't wired up yet — that text is out of
> date: every switch on this page does what the page says. Select **Turn off**
> on the notice to shrink it to a one-line reminder (**Turn on** brings it
> back), or **Edit notice** to reword it.

---

## What people see after a change, and how fast

| Who | When they see the change |
| --- | --- |
| You, in the tab you made it in | Immediately. |
| The server | Immediately on the server process that saved the change. Other server processes see it within about two seconds. If they can't reach Redis, they keep switch values for up to 30 seconds. |
| Everyone else | Their browser checks when the product loads, whenever they switch back to its tab, and every minute while it stays in view — so the change reaches them within about a minute and a half at most. Nobody needs to reload. |

Turning a switch off makes a capability unavailable; it never deletes
anything. Turning it back on restores the capability as it was.

If someone tries something you have just turned off — say, from a tab that
hasn't caught up yet — the server refuses it, and they see an **Access
denied** card whose text names what is turned off.
[Messages people see when a switch is off](#messages-people-see-when-a-switch-is-off)
helps you match a report to a switch.

---

## Before you turn something off

> **Tip:** Every switch acts on everybody at once, and the person who notices
> is rarely you. Before you confirm:
>
> - Read **In your estate, right now** in the dialog — it counts what the
>   switch would touch on *your* deployment (for example, how many invite
>   links are still live).
> - Read **This also stops**. Some switches only work while another is on, so
>   one change can quietly silence two.
> - Warn people first with a banner from **Administration → Announcements**
>   (see [The Admin Console](/guide/governance-ops)).
> - Prefer the narrowest switch that solves your problem. To protect a
>   struggling graph store, **Lineage trace** is a smaller step than **Version
>   control**.
> - Missed the 8-second **Undo**? Turn the switch back on — nothing was
>   deleted.

---

## Read the page at a glance

The bar under **This deployment** splits every switch into four states. Select
a state in the legend to jump to a switch in it.

| Legend | Meaning |
| --- | --- |
| **Available** | On, and working for everyone with permission to use it. |
| **Limited** | A list switch (**View modes**) with some options withdrawn. |
| **Turned off** | Off — your users can't do this. They're also named in the *Your users cannot…* line under the bar. |
| **No effect** | Switched on, but something it depends on is off, so it does nothing. They're also named in the *On, but having no effect:* line. |

Badges in the right-hand pane tell you how a switch behaves:

| Badge | Meaning |
| --- | --- |
| **Enforced by the server** | Turning it off doesn't just hide a button — the server refuses the request. |
| **Not enforced — the endpoint still answers** | The switch only changes what the browser shows. On a new deployment the summary says **3 switches are not enforced**: **Guided product tours** and **Fold distant layers**, which only change the screen, and the retired **Roll up lineage to unloaded entities**. |
| **Security setting** | If the setting can't be read, the more restrictive answer is assumed. |
| **Preview — still being built** | A preview that ships off. Turning it on exposes unfinished work to everyone. |
| **Being removed** | On its way out. Don't rely on it. |

Under each switch, *Turned off by … · …* says who last changed it and when;
*Never changed — this is the shipped default.* means nobody has.

---

## Reset every switch to its default

1. Select **Reset to defaults** at the top of the page. The **Reset to
   defaults** dialog asks *Reset all features to their default values? This
   cannot be undone.*
2. Select **Reset**. A **Saved** notification appears and every switch returns
   to the default in the tables below.

---

## Two settings this page can't change yet

**What everyone can see** (Analytics) and **Publishing views to everyone**
are choices between levels, not on/off switches. The page lists each one with
a switch that reads on, but it has no control for picking a level, and turning
it off is refused with an error. Both keep their defaults — **Show colleagues**
and **Workspaces decide** — until someone changes them through the features
API, which needs the same Super admin role (see [API features](/docs/api-features)).

---

## All switches

Grouped as on the page. **Key** is the switch's name in the API and
configuration — it isn't shown on screen, but it's what your platform team
will ask for.

### Editing

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Edit mode** (`editModeEnabled`) | On | Lets people change the data itself: edit entities and their properties in a draft of a view, then publish the draft. A data source without version control stays read-only. | Everyone who edits. Views become read-only, edit controls disappear from the entity drawer and the canvas, and the server refuses node and edge changes. Reading, filtering and exporting keep working. | [Editing in a Draft](/guide/editing-in-a-draft) |

### View Modes

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **View modes** (`allowedViewModes`) | All four: **Graph**, **Hierarchy**, **Context View**, **Layered Lineage** | Chooses which layouts a new view may use. | People building views. A withdrawn layout disappears from the View wizard and the server refuses new views in it. Views already built in it keep working and stay editable. | [Creating Views](/guide/creating-views) |
| **Layout templates** (`layoutTemplatesEnabled`) | On | The **Templates** library of reusable layer layouts to start Context Views from — built-ins, your organization's, each workspace's and people's own — with sharing, versions and updates offered to the views built from a template. | Everyone building views. **Templates** leaves the sidebar, the Dashboard, search and the command palette; the View wizard offers only the layouts the data suggests; **Save layers as a template** and template updates disappear from views; and the server refuses every template request. Nothing is deleted: views built from a template keep their layers, and turning it back on brings every template, share, version and favorite back. | [Creating Views](/guide/creating-views) |

> **Note:** The View wizard builds **Graph**, **Hierarchy** and **Context
> View** views. **Layered Lineage** only governs older views of that type. If
> you leave it as the only layout on, the wizard still shows its three layouts
> and the server refuses the new view.

### Authentication

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Self-registration** (`signupEnabled`) | Off | Lets anyone who reaches the sign-in page create their own account. | Strangers. The create-account link disappears and the server refuses registration. Invited people can still register, and everyone signs in as normal. | [Users & Access](/guide/users-access) |
| **Invite links** (`inviteLinksEnabled`) | On | Lets admins create shareable sign-up links that carry a role and group assignments. | Admins can't create links (**Invite by Link** disappears from **User Management**), and every link already sent stops working at once. Outstanding links stay listed so you can review and revoke them; turning this back on revives any that haven't expired. Use it as a kill switch when a link leaks. | [Users & Access](/guide/users-access) |
| **API keys** (`apiKeysEnabled`) | On | Lets people create API keys that act as them, so scripts and services can read and change the views and data they can reach. | Everyone using a key: every key stops working within half a minute, and nobody can create one. Keys are kept — people can still see and revoke theirs in the app, though a key can't end itself while this is off — and turning this back on brings back every key still in date, service accounts' included. Use it to stop all keys at once while you look into misuse. | [API Keys](/guide/api-keys) |
| **Longest an API key may live** (`apiKeyMaxLifetime`) | No maximum | The longest any key may stay valid, counted from when it was made: 30, 90, 180 or 365 days, or no maximum. | Not a switch but a ceiling. Lowering it applies to keys that already exist: one older than the new maximum stops working at once, and its owner has to make a new one. | [API Keys](/guide/api-keys) |
| **Pause keys of people who stop signing in** (`apiKeySsoSignInWindow`) | After 30 days | For people who sign in through your identity provider: their keys pause after this long without a sign-in there, and resume when they next sign in. | With **Never pause**, someone removed from your identity provider keeps working keys until you suspend them or revoke their keys. People who sign in with a password are not affected. The same window decides whether a service account's manager still counts: one who hasn't signed in for this long no longer does, and an account left with none starts its grace period. | [API Keys](/guide/api-keys#paused-keys) |
| **Accept a fresh sign-in round trip for API keys** (`apiKeySsoRoundTripStepUp`) | Off | Creating or rotating a key asks the person to confirm it's them. Through an identity provider that means a sign-in the provider proves happened in the last 15 minutes, which OIDC and SAML connections report; through an Enterprise gateway, the gateway confirming the company session. Portal connections can do neither; with this on, a sign-in through one in the last 15 minutes is accepted instead. | Off, people who sign in through a portal connection can't create or rotate keys (they can still use and revoke the ones they have). On, anyone at an unlocked machine whose portal signs them back in silently can make a key. People on OIDC, SAML or Enterprise gateway connections, and people who sign in with a password, are not affected either way. | [API Keys](/guide/api-keys#confirming-its-you) |
| **Keep a service account's keys working after its last manager goes** (`serviceAccountUnmanagedGrace`) | For 14 days | A service account's keys work while someone in good standing manages it. When its last manager goes — suspended, removed, or no longer signing in — they keep working for this long (0, 7, 14 or 30 days), so an integration keeps running while you appoint a successor. Administrators are told at once, and again three days before the keys pause. | Not a switch but a period. With **Pause at once**, an integration stops as soon as its service account has no manager left, until you appoint one. Personal keys are not affected. | [Service Accounts](/guide/service-accounts) |
| **Find a workspace** (`workspaceDirectoryEnabled`) | Off | Lets everyone who can sign in browse the organization's workspaces (what each is for, who answers its requests and how access works) and ask to join one. | People without a workspace, and anyone looking for another. Off, the **Find a workspace** tab disappears from **Workspaces** and the server refuses the directory; people can still ask to join from a link someone shares with them, and approvers still answer every request. On, every workspace's name and description is visible to everyone who can sign in, except the workspaces whose admins hide them. | [Requesting Access](/guide/requesting-access) |
| **Playground** (`playgroundEnabled`) | Off | A common area anyone who can sign in opens from the sidebar, to build graphs of their own from blank, try views out and see what others made — without access to any team's workspace or its data. Opening it makes the person a Playground member, recorded like any other access. A platform administrator sets it up first: its sandbox provider, the starter data models people may begin from, how many graphs and semantic layers of their own each person may have, and how many rows one import may carry. Members build versioned data sources on the organization's published, organization-wide semantic layers, or on semantic layers of their own that they edit themselves. Experiments don't expire; that quota is the only limit. Nothing of production can be attached or moved into it, each person changes only what they made, and nothing in it is published to everyone. It needs **Version control** and **Build lineage from scratch**: turning it on here turns them on too. A security switch: off if its value can't be read. | People with no workspace, and anyone trying things out. Off, the Playground leaves the sidebar, the Dashboard and **Workspaces**, and the server refuses new members and new graphs there. People already in it keep it, with everything they made, and can still move an experiment into a workspace; an administrator still sees it. | [The Playground](/guide/playground) |
| **Workspace requests** (`workspaceRequestsEnabled`) | Off (preview) | Lets anyone who can sign in ask for a workspace of their own: its name, what it's for, the teammates to add and the graphs they built in the Playground to bring along. Org and Super Admins answer under **Workspaces → Requests**: approve it (under another name if they like), send it back with a question, or decline it. Approving creates the workspace, makes the requester its **Workspace Admin** and their teammates its **Members**, and moves the chosen Playground graphs into it with their views. A graph that can't move stays in the Playground, and the request says why. | People who need a workspace and can't create one. Off, **Request a workspace** and the requests screens disappear, the server refuses new and resubmitted requests, and waiting ones aren't brought up again. Requests already sent are kept and come back when it's turned on (the API still reads, withdraws and answers them); workspaces made from them keep everything. | [Requesting a Workspace](/guide/requesting-a-workspace) |
| **Data requests** (`dataRequestsEnabled`) | Off (preview) | Lets anyone who can see a workspace's data sources ask for more to be connected to it: where the data lives (Snowflake, Databricks, BigQuery, PostgreSQL, dbt, DataHub, Neo4j, a file or something else), what of it, why, how soon, and who knows it. Org and Super Admins answer every workspace's requests under **Workspaces → Requests**: start one (it becomes theirs), mark it connected — naming the data source it became — or decline it. A workspace's admins may start and connect that workspace's requests too, and a data source's named Owner or Stewards may mark a request connected as their source. Nobody answers their own request. | People who need data they can't add themselves. Off, **Ask for data** and the data requests screens disappear, the server refuses new requests, and nobody is reminded of waiting ones. Requests already sent are kept and come back when it's turned on (the API still reads, withdraws and answers them); data sources connected for them are kept. | [Requesting Data](/guide/requesting-data) |

### Lineage

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Version control** (`versioningEnabled`) | On | Drafts, reviews, publishing, history and rollback for data sources — the whole change workflow. | Everyone who edits or reviews. Every version-control surface is hidden and canvases become view-only: no drafts, reviews, publishing or blank models. History is kept, background sync of versioned data keeps running, and turning it back on restores everything. The widest switch on the page. | [Versioning & Change Control](/guide/versioning-change-control) |
| **Forks** (`forksEnabled`) | Off (preview) | Lets people fork a data source's graph into a copy of its own to work in, with its own drafts and history, and propose its changes back as a review. Needs **Version control** on. | People working in forks. No fork can be made and every fork becomes read-only: the server refuses its drafts, saves, imports, updates from its parent and reviews, and the screens stop offering **Fork**, **Update from parent**, **Propose to parent** and approving or merging a fork's review, saying that forks are turned off. Forks stay listed and readable, and can still be moved to the trash and restored. Turning it off never touches the graph a fork came from and deletes nothing; turning it back on restores every fork as it was. | [Versioning: Forks & Residency](/docs/versioning-forks-and-residency#turning-forks-on) |
| **Graph residency** (`residencyEnabled`) | Off (preview) | FalkorDB keeps each versioned graph by its class (Always, Standard or Coldline) and by each master's memory: what goes unread, or doesn't fit, is evicted and loaded again when it's needed, and an evicted graph reads from Postgres meanwhile. The first eviction waits 90 seconds after it's turned on. Turning it on asks first, and says what it means. Needs **Version control** on. | Administrators of the graph store. Every graph stays loaded, as before residency. Turning it off brings evicted graphs back as memory allows; until then they read from Postgres, more slowly. Classes and values are kept and apply again once it's on. | [Versioning: Forks & Residency](/docs/versioning-forks-and-residency#16-turning-residency-on) |
| **New-version builds** (`candidateKeysEnabled`) | Off (preview) | A large publish, and rebuilds and moves of keys the platform owns, are built in a second FalkorDB key while the current one keeps serving, then readers are switched to it. Needs **Version control** on, and room in FalkorDB for a second copy of the largest graphs. | Administrators of the graph store. Every change is written into the key that serves reads, as before; during a large import, readers may see the graph partly updated. The pacing of those writes and the limits on reads from Postgres apply either way, under Admin → Infrastructure → Versioned graphs → New-version builds. | [Versioning: Projection & Cache](/docs/versioning-projection-and-cache) |
| **Reconcile imports in memory** (`importInMemoryReconcile`) | Off | An import compares its file with the graph in memory, a batch at a time, and writes into Postgres only the rows that change something: a full snapshot sent again with a few rows changed stages a fraction of the rows and write-ahead log, and finishes sooner. The file is read twice, nodes then edges. Imports into an empty graph, and into types matched by team keys, run as before. Needs **Version control** on. | Nobody: every row of an import's file is staged in Postgres before it is compared with the graph, as before. An import already under way keeps the way it started; the switch applies to imports that start after it changes. | [Versioning: Import & Export](/docs/versioning-import-export#3f-reconciling-in-memory) |
| **Lineage trace** (`traceEnabled`) | On | Follows a node's lineage upstream and downstream, from the graph and the Context View. | Everyone who traces. The **Trace Lineage** button disappears from the view's toolbar and the server refuses trace requests. People can still browse and expand the graph by hand. | [Tracing Lineage on the Canvas](/guide/exploring-graph) |

### Semantic Layers

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Edit semantic layers** (`semanticLayerEditMode`) | On | Create, change and delete semantic layers. | Everyone, admins included. The layer editor opens read-only and the server refuses create, update, delete, new versions and imports. Publishing, cloning and exporting still work. A Playground member's own layers stay theirs to change. | [The Semantic Layer](/guide/semantic-layer) |
| **Let non-admins edit layers** (`semanticLayerNonAdminEditing`) | On | Lets people who aren't Super admins or Org admins edit layers, if they hold the permission to manage them. | Workspace admins and data engineers. Their edit controls are hidden and the server refuses their changes. Has no effect while **Edit semantic layers** is off. A Playground member's own layers stay theirs to change. | [The Semantic Layer](/guide/semantic-layer) |
| **Import layers** (`semanticLayerImportEnabled`) | On | Brings a layer in from an exported JSON file, as a new layer or a new version. | People importing. **Import JSON** disappears from a layer's menu and the server refuses uploads. The editor and exporting still work. Does nothing while **Edit semantic layers** is off. | [The Semantic Layer](/guide/semantic-layer) |
| **Export layers** (`semanticLayerExportEnabled`) | On | Downloads a semantic layer as JSON. | People exporting. **Export JSON** disappears from a layer's menu and the server refuses the download. Reading and editing are unaffected. | [The Semantic Layer](/guide/semantic-layer) |
| **Suggest from graph** (`semanticLayerAutoSuggest`) | On | Scores existing layers against a connected data source, so onboarding can recommend the best fit. | People onboarding data. The suggestion step and match percentages disappear from the onboarding and data-source wizards, and layers are chosen by hand. | [The Semantic Layer](/guide/semantic-layer) |
| **Layer history & audit** (`semanticLayerVersionHistory`) | On | Shows every past version of a layer and who changed what, when. | Everyone. The history and audit tabs disappear and the server refuses them. Versions are still kept and recorded, and come back when you switch this on. | [The Semantic Layer](/guide/semantic-layer) |
| **Create semantic layers** (`semanticLayerCreation`) | On | Starts new semantic layers: a blank draft, one built from a graph, a clone, or a file imported as a new layer. | Everyone, admins included. **New semantic layer**, **Clone** and **Import as new** are switched off, saying why, and the server refuses them. Existing layers can still be changed, versioned, published and exported. Who may create layers while it is on is the `workspace:ontology:create` permission. A Playground member still makes layers of their own there. | [The Semantic Layer](/guide/semantic-layer) |

### Data Governance

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Export graph data** (`graphExportEnabled`) | On | Lets people download lineage data — a graph's nodes and edges — as a file. | Everyone who exports. Export controls disappear and the server refuses every export and download. Files already downloaded aren't recalled. If you're closing exports for confidentiality, also turn off **Export layers**. | [Import & Export](/guide/import-export) |
| **Publishing views to everyone** (`enterpriseViewPolicy`) | **Workspaces decide** | A ceiling on how far a workspace may open publishing (**Enterprise** visibility): **Workspaces decide**, **Always require approval** or **Not available**. | View owners and publishers. With **Always require approval**, people can only ask and a publisher answers; with **Not available**, Enterprise is withdrawn from new work. Published views keep working and can always be unpublished. See [Two settings this page can't change yet](#two-settings-this-page-cant-change-yet). | [Who can see a View](/guide/managing-views#who-can-see-a-view) |
| **Native read-only queries** (`nativeQueryEnabled`) | On | Lets people who may query a data source write and run their own read-only Cypher on it (FalkorDB and Neo4j), from the search panel's **Cypher** tab. A security switch: off if its value can't be read. | People who run their own queries. **Edit and run** and the shares' **Query data** switch disappear, and the server refuses every native query. Searches and the compiled Cypher the tab shows are unaffected. Who may run them otherwise is decided by the `workspace:native-query:read` permission and by shares. | [Advanced Search](/guide/advanced-search#your-own-cypher) |
| **AI assistant** (`aiAssistantEnabled`) | Off (preview) | Lets people ask about their data, lineage and this product in plain language, have Advanced Search write searches and Cypher for them, and lets other teams' agents read the product's knowledge over MCP. Answers come from the AI connection set under **Administration → AI**. A security switch: off if its value can't be read. | Everyone who uses the assistant. The assistant panel and its launchers, **Ask AI** in the search panel, **Draft with AI** in the Cypher tab and **Administration → AI** disappear, and the server refuses every AI request — including ones already in flight. Searching, tracing and the rule-based **Ask in plain words** are unaffected, and nothing is deleted. Who may use it is decided by the `workspace:ai:use` permission. | [AI Assistant](/guide/ai-assistant) |
| **Build lineage from scratch** (`blankModelsEnabled`) | On | Lets people draw a lineage model by hand, with no data source behind it. | People building views. **Start from blank** disappears from the View wizard and the server refuses to create one. Existing blank models keep working. Needs **Version control** on. | [Creating Views](/guide/creating-views) |
| **View versions, import and export** (`viewPortabilityEnabled`) | Off (preview) | A view's design history people can compare and restore, and moving views between environments as files. **Export views** and **Import views** decide which directions are allowed. | Everyone. Versions, Export and Import disappear from views, the Explorer and the View wizard, and the server refuses them. Versions keep being recorded, so turning this on later shows each view's whole history. | [Import & Export](/guide/import-export) |
| **Export views** (`viewExportEnabled`) | On | Downloads a view's design — layers, assignments and settings — as a file. Does nothing while **View versions, import and export** is off. | People exporting views. Export actions disappear and the server refuses to build the file. Files already downloaded aren't recalled. | [Import & Export](/guide/import-export) |
| **Import views** (`viewImportEnabled`) | On | Brings a view in from another environment's file, checks it against a data source here, and creates or updates a view. Does nothing while **View versions, import and export** is off. | People importing views. The import journey disappears from the View wizard, the Explorer and the workspace Views manager, and the server refuses uploads. | [Import & Export](/guide/import-export) |
| **Data source details** (`dataSourceMetadataEnabled`) | Off (preview) | Lets people describe each data source — a description, links to read more, and tags — and say whether to trust it: its sensitivity (**Public**, **Internal**, **Confidential** or **Restricted**) and its status (**Certified**, **In review** or **Deprecated**). Anyone who manages a source edits its description, links and tags; only the workspace's admins and the source's named **Owner** and **Stewards** set its sensitivity and status. Each source also shows how it was connected and an **Activity** tab. Sensitivity is not the admin-only *Restricted* publishing setting. Also lets people name a source's data contacts. | People describing or choosing data. Off, the About card, trust badges, tag filter and Activity tab disappear and the server refuses changes. Everything already written is kept. | [Describing and Trusting Data](/guide/describing-data) |

### Display & UI

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Node sorting controls** (`nodeSortingEnabled`) | On | Lets people choose how nodes are ordered in a Context View layer — alphabetical, by type, by size, or a custom order dragged into place in a draft. | People curating Context Views. The per-layer sort menu and drag-to-reorder disappear. Orders already saved still show exactly as curated. | [The Lineage Lens & Context View](/guide/lineage-lens) |

### Notifications

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Announcements** (`announcementsEnabled`) | On | Shows announcement banners to everyone. | Everyone. Banners stop appearing because the server serves none. Your announcements are hidden, not deactivated, and return when you turn this back on. | [The Admin Console](/guide/governance-ops) |
| **Questions and conversations** (`conversationsEnabled`) | Off (preview) | Lets anyone who can open a view or a data source ask the people behind it about it — the view's owners and the source's data contacts — openly or privately, mention colleagues who can open it too, answer and accept answers, and watch a view or a source for new questions. A question reaches only people who can open what it is about. Workspace admins name each source's **Owner** and **Stewards** on its Overview; whoever manages the source changes the Stewards, and only workspace admins or the current Owner change the Owner. A source's named Owner and Stewards can also mark a data request connected as their source. | Everyone asking or answering. Off, questions, profiles and question counts disappear: nobody can ask, reply, edit, watch or change data contacts (unless **Data source details** is on), and reminders and watcher notices stop. Everything already said is kept and comes back when it's turned on (the API still reads, closes and deletes it), and deleted messages are still blanked after 30 days. | [Asking Questions](/guide/asking-questions) |

### Analytics

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Analytics for everyone** (`analyticsPublicEnabled`) | Off | Opens a redacted Analytics section to every signed-in person. | Everyone without an Analytics permission: **Analytics** disappears from their sidebar and the server refuses them. Super admins, Org admins and Org auditors keep the full section either way. | [Analytics](/guide/analytics) |
| **What everyone can see** (`analyticsPrivacyMode`) | **Show colleagues** | How much people without an Analytics permission see: **Aggregate only**, **Show colleagues** or **Show colleagues and operations**. | A level, not a switch — see [Two settings this page can't change yet](#two-settings-this-page-cant-change-yet). If the value can't be read, Analytics falls back to aggregate only. | [Analytics](/guide/analytics) |
| **Show every workspace in Analytics** (`analyticsWorkspaceVisibility`) | Off | Reports every workspace's name and figures in Analytics, including workspaces the reader isn't in. Reporting only — it never grants access. | People without an Analytics permission: workspaces they aren't in appear as locked rows, counted in the totals with their name and figures hidden. | [Analytics](/guide/analytics) |
| **Let people contact each other from Analytics** (`analyticsShowEmailAddresses`) | Off | Shows a colleague's email address beside their name, where they're attached to something the reader can already open — never on the platform-wide activity ranking. | People without an Analytics permission: names still appear (depending on **What everyone can see**); addresses don't. | [Analytics](/guide/analytics) |

### Experimental

| Switch (key) | Default | What it does | When it's off, who notices | Read more |
| --- | --- | --- | --- | --- |
| **Guided product tours** (`toursEnabled`) | Off (preview) | Offers new users an in-product walkthrough and lets anyone replay it from **Help**. | Nobody loses anything: no tour is offered and **Take a tour** is hidden. Help and every guide stay available. | [Welcome](/guide/welcome) |
| **Fold distant layers** (`canvasLayerFoldEnabled`) | Off (preview) | Offers a **Fold** button on the Context View when a view is wider than the screen, so layers outside the part being read fold into slim spines. Each person still chooses whether to fold. | People reading wide Context Views. Every layer stays full width and wide views scroll sideways; folding one layer from its header still works. | [The Lineage Lens & Context View](/guide/lineage-lens) |
| **Roll up lineage to unloaded entities** (`canvasLineageRollupEnabled`) | Off | Retired: nothing reads it, so it has no effect either way. A line to an entity the canvas hasn't loaded always rolls up to the nearest container on screen. | Nobody. It shows **Being removed** and will be removed in a later release. | — |
| **One placement rule for every view surface** (`placementContractEnabled`) | Off (preview) | Uses one shared rule to decide which layer each entity sits in, everywhere views place entities — the canvas, the View wizard's preview, trace lanes, search badges, edit mode and view imports — so they can't disagree. | Off keeps today's placement, including its known disagreements. Saved views aren't changed either way. While it's on, creating a view or saving its layers refuses a layer rule that can never match. Ask your platform team to run the placement dry run before you turn it on. | [Navigating Layers](/guide/navigating-layers) |
| **Subset views: a search's matches as a view** (`searchViewsEnabled`) | Off (preview) | Lets people keep an Advanced Search's matches inside a view as a view of their own — a *subset view* — that is always current, any size, and made at once. It is laid out like the view it came from, follows that view's layers as they change, and is shared like any other view. Each layer is read by the search engine and shared by everyone asking the same question. | People who make views, and people who read large ones. **Save as view…** disappears from search results, subset views can't be made or changed, and a subset view's canvas says **Subset views are turned off** instead of listing matches. A narrowing can still be saved as a list while **Narrow: chosen entities and what they reach** is on. Nothing saved changes, and every other view works as before. | [Managing Views](/guide/managing-views#subset-views-a-searchs-matches-as-a-view) · [API Guide](/docs/api-guide#make-a-view-of-a-searchs-matches-inside-another-view) |
| **Revision history viewer: the graph as it was** (`revisionViewerEnabled`) | Off (preview) | Lets people open a data source's published graph as it was at any past revision, or at the end of a past month, read-only, with what changed since — and compare any two revisions. A past revision costs what changed since, never the whole graph, and makes no copy of it. | People who audit or explain a model's history. No past revision can be opened on the canvas or compared with another; each revision's own changes, Undo and Restore are listed as before. Nothing is changed or deleted. | [Versioning & Change Control](/guide/versioning-change-control#see-the-history) |
| **Narrow: chosen entities and what they reach** (`viewMembershipEnabled`) | Off (preview) | Lets people narrow a Context View to the entities they choose and what those reach — what is inside them, their sources and consumers to a number of steps or the whole way — from an entity's right-click menu, a selection, or search results. Worked out on the server and shared by everyone asking the same thing. Sources and consumers also need **Lineage trace**. A narrowing can be **saved as a view** of its own, as a list of its members: **Auto-updating**, which brings itself up to date when it is opened after its data changed, or a **Snapshot**. | People reading large views, and people who create views. **Narrow** disappears, and so does saving as a list (**As a list of its members** in the **Save as a view** panel, and **Save as view…** in the trace dock's **Export & save**). **Save as view…** on search results stays while **Subset views: a search's matches as a view** is on, because it makes a subset view. The server refuses `POST /graph/members`, `/graph/members/plan`, `/views/from-members` and a list view's membership routes. Views already made as lists keep the members they last had and stop updating: an auto-updating one's chip reads **Updates paused**, and it catches up the next time it is opened with this on. A snapshot shows no chip. Everything else works as before. | [Tracing Lineage on the Canvas](/guide/exploring-graph#show-only-some-entities-and-what-they-reach) · [Managing Views](/guide/managing-views#views-made-from-a-query) |

---

## Messages people see when a switch is off

When a switch stops someone who is signed in, the server refuses the request
and they see a floating card at the bottom of the screen headed **Access
denied**, with the server's message as its text (it closes by itself after a
few seconds). The heading says *access*, but nothing is wrong with their
permissions — the switch is what stopped them.

People without an account see it differently. With **Self-registration** off,
the sign-up page simply returns them to the sign-in page. With **Invite links**
off, an invitation link says *Invite links are turned off for this deployment.
Ask an administrator to set up your account.*

> **Note:** When the refused action belongs to a workspace, the same card also
> offers **Request access**. Requesting workspace access can't help with a
> switched-off feature; only turning the switch back on can.

Match a reported message to its switch:

| The message starts with… | Switch |
| --- | --- |
| "Publishing views to everyone is turned off for this deployment." | **Publishing views to everyone** |
| "Version control is turned off for this deployment." | **Version control** |
| "Forks are turned off for this deployment." | **Forks** |
| "Lineage tracing is turned off for this deployment." | **Lineage trace** |
| "Editing is turned off for this deployment, so views are read-only." | **Edit mode** |
| "Self-registration is turned off. Ask an administrator for an invitation." | **Self-registration** |
| "Invite links are turned off for this deployment." | **Invite links** |
| "That view type is not available in this deployment." | **View modes** |
| "Layout templates are turned off for this deployment." | **Layout templates** |
| "Exporting graph data is turned off for this deployment." | **Export graph data** |
| "Running your own queries on a data source is turned off for this deployment." | **Native read-only queries** |
| "View versions, import and export are a preview that is turned off for this deployment." | **View versions, import and export** |
| "Exporting views to a file is turned off for this deployment." | **Export views** |
| "Importing views from a file is turned off for this deployment." | **Import views** |
| "Narrow — showing a view's chosen entities and what they reach — is a preview that is turned off for this deployment." | **Narrow: chosen entities and what they reach** |
| "Subset views — a view of a search's matches inside another view — are a preview that is turned off for this deployment." | **Subset views: a search's matches as a view** |
| "Building a lineage model from scratch is turned off for this deployment" | **Build lineage from scratch** |
| "Semantic layers are read-only for this deployment." | **Edit semantic layers** |
| "Only administrators can change semantic layers in this deployment." | **Let non-admins edit layers** |
| "Importing semantic layers is turned off for this deployment." | **Import layers** |
| "Exporting semantic layers is turned off for this deployment." | **Export layers** |
| "Suggesting a semantic layer from the graph is turned off for this deployment." | **Suggest from graph** |
| "Semantic layer history is hidden for this deployment." | **Layer history & audit** |
| "Creating new semantic layers is turned off for this deployment." | **Create semantic layers** |
| "Analytics isn't open on this deployment" (a page, not a message) | **Analytics for everyone** |

Most messages end by saying an administrator can change it under **Admin →
Features** — that's **Administration → Features** in the sidebar.

---

## Where to next

- [Analytics](/guide/analytics) — when you want to see what the four Analytics
  settings mean for the people reading it.
- [Users & Access](/guide/users-access) — when you want to manage sign-up,
  invitations and who holds the Super admin role.
- [The Admin Console](/guide/governance-ops) — when you want to announce a
  change before you make it.
- [Feature flags lifecycle](/docs/feature-flags-lifecycle) — when an engineer
  needs to add, wire or retire a switch.
