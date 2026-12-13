# Advanced Search

*For Viewers and Builders.* Advanced Search finds every entity in a View that
matches what you describe — a name, a tag, a property value, a place in the
lineage — however large the View is. Ask in plain words, start from a recipe,
or build the query as a sentence, counted as you go. It lights the matches up
on the canvas, counts them in every container, and keeps the searches you use
again, for you or for everyone who opens the View. This page shows you how to
ask, narrow the results, act on the matches, and save the searches you reuse.

It can find the **edges themselves** too: every relationship from the entities
you describe to the ones you describe next, with both ends and their parents —
see [Finding Connections](/guide/finding-connections).

> **Note:** *The one-sentence model* — A search is a set of **filters** (joined
> with AND, OR and NOT) run over **one View**. The same filters power the quick
> search box, the Advanced Search panel, saved searches and
> [display rules](/guide/display-rules).

---

## Get started in 5 minutes

1. **Open a View** and press `⌘⇧F` / `Ctrl+Shift+F`. The **Advanced Search**
   panel opens beside the canvas, ready for filters.
2. **Add a filter** — type `dataset` into **Search by name, tag, type,
   property…** and pick **Everything of type dataset**, or choose **Add filter
   → Tags & properties → Tag is…** and pick `PII`. Each filter is a card, and
   the matches light up on the canvas as you edit.
3. **Add another** the same way. Filters join with **AND**; click it between
   two cards to match any of them instead.
4. **Narrow from the answer** — a type chip keeps one type, a breadcrumb looks
   inside a container. **Isolate** in the match bar shows only the matches and
   their containers; **Highlight** goes back.
5. **Choose Save**, name it "Customer PII", and pick **Everyone on this view**
   (or **Just me**). It's now one click away in the **Library**.

That's the whole loop: filter, refine, act on the canvas, keep. Two more ways
in sit beside the filters: **Or ask in plain words…** — `datasets that feed
dashboards` reads back what it understood, and how many it finds, before
anything runs — and the **Sentence** view, which reads the query the way you'd
say it. Not sure where to start? The empty panel offers **recipes**, each with
how many it finds in this View. For one word, the header's **Search this
view…** box (press `/`) is quicker: see [The search box](#the-search-box).

---

## Where to find it

| Surface | Where | How to open |
| --- | --- | --- |
| **Search box** | The header of a View (**Search this view…**) | Click it, or press `/` anywhere on the canvas |
| **Advanced Search panel** | The left side of the canvas | `⌘⇧F` / `Ctrl+Shift+F`, the ✨ **Refine** button in the search box, `⌘↵` in the search box, or **See all … results** in its list |
| **Search button** | The Graph and Hierarchy canvases (no header box) | Click **Search ⌘⇧F**, or press the shortcut |
| **Search Studio** | Over the canvas, opened out from the panel | **Open Search Studio** (⤢) in the panel's header, or `E` in the panel |
| **Command palette** | `⌘⇧P` / `Ctrl+Shift+P` on a Context View | **Ask about this view** or **Open Search Studio** |
| **Property Manager** | **Properties** in the View's header | **Find all using this** / **Find missing this** on a property opens the panel with that search |

---

## The search box

The search box is the fastest way in. It searches the **whole View** on the
server as you type (from two characters; **Enter** searches even one).

- **Look in** narrows where the word must appear: **Everything**, **Name**,
  **Description**, **Tags**, or any property the View's entities carry.
- **Match** chooses **Contains**, **Starts with**, **Ends with** or **Is
  exactly**.
- The list shows the **Top matches** (the first ten). **↑ / ↓**, **Home** and
  **End** move through them; **Enter** reveals one on the canvas.
- **Esc** closes the list first, then clears the search (and its highlights).
- A scope chip — **inside *Orders* ×** — means the search is limited to one
  container. Remove it with **×**.
- Your last five searches in this View come back when you focus an empty box.
- When nothing matches, it says what it looked for — *No name inside Sales
  starts with "zzz"* — and offers broader searches: **Contains**, **Look in
  everything**, **Whole view**.

What you type becomes a real filter, so **Refine** opens the panel on exactly
the same query, ready to extend.

---

## The Advanced Search panel

The panel has a header — **Search**, where it searches, **Refine**, **Library**,
**Options**, **Open Search Studio** — a query card, and the results. Resize it
from its edge: drag it, or focus it and use the arrow keys.

### Where the search runs

Pick the scope from the header's scope menu:

| Scope | What it searches | Use it when |
| --- | --- | --- |
| **All nodes in this view** *(Recommended, the default)* | Everything the View contains, including containers you haven't expanded | Almost always |
| **Visible nodes** | Only what's on the canvas right now | You want a quick answer about what's in front of you |
| **Entire data source** *(Power user)* | The whole data source, past the View's boundary — results may include entities that aren't in this View | You're looking for something the View leaves out. You confirm before it switches |

A search never shows you anything the View's own permissions don't allow: the
server works out the View's boundary itself, whatever the browser sends.

### Ask in plain words

Ask on the query card — **Or ask in plain words…** under the filters in
**Form** (in Connections, under From and To), at the top in **Sentence**. While
the query is empty it offers questions to **Try**. Type a question the way
you'd say it:

| You ask | It reads as |
| --- | --- |
| `datasets tagged PII` · `#PII` · `PII columns` | Datasets with the tag · anything tagged · columns tagged |
| `unused datasets` · `dead ends` · `sources` · `orphaned columns` | The lineage shape: nothing downstream · nothing upstream · no lineage at all |
| `undocumented datasets` · `unowned datasets` | No `description` · no owner — the View's own owner property (`owner`, else one named for owners) |
| `datasets that feed dashboards` · `dashboards fed by datasets` | A relationship, up to 3 hops — `directly` for one hop, `within 6 hops` for six (10 at most) |
| `datasets that feed no dashboards` · `only feed dashboards` · `feed at least 2 dashboards` | None of them · every one · a count |
| `datasets in Snowflake` · `datasets inside "Sales Ops"` · `datasets in the gold layer` | Inside a container you name · in a layer |
| `datasets owned by alice@corp` · `with more than 1M rows` · `updated in the last 7 days` | Property comparisons |
| `datasets that feed "CFO Revenue"` | A named entity, in quotes — with what is inside it (**it and what's inside**), as the canvas's right-click questions take it; pick **just it** for the entity alone |
| `what does orders feed` · `what does orders affect` · `impact of orders` · `what breaks if orders changes` | Everything *orders* feeds, up to 3 hops — `directly` or `within 5 hops` as above; `which dashboards does orders feed` keeps to one type |
| `where does orders come from` · `what does orders depend on` · `what does orders use` | Everything that feeds *orders* |
| `what does "Sales Ops" contain` · `what is orders linked to` | Everything inside it · everything linked to it |
| `datasets with more than 100 columns` | How many it holds: a count of the columns inside |
| `what flows from bronze to gold` · `connections between datasets and dashboards` | A [Connections](#connections-the-edges-themselves) search between two places: the lineage edges from one to the other · every edge between them, either way. A word that names a layer reads as the layer, with chips for its other readings |
| `path from orders to revenue` · `how does orders reach revenue` · `how is orders connected to revenue` | A route search: the routes from one to the other, downstream, up to 4 hops (3 when both ends are conditions) — `between` and `connected` go either way. A name on its own is that entity |
| `tables` · `columns` · `fields` · `reports` · `databases` · `pipelines` · `jobs` | The words catalogs use, for this View's types: datasets · schema fields · dashboards · containers · data flows · data jobs — when the View has the type and none of its own goes by the word |
| `connections from columns tagged PII to dashboards` · `edges from datasets to the gold layer through produces, either way` | A [Connections](#connections-the-edges-themselves) search — each end read as a question of its own; `through …` names edge types or a class, `either way` both directions |

As you type it **reads the question back** — **Reads as**, and how many it
matches — before anything changes. A word with more than one reading, such as
a tag that is also a container's name, shows its readings as chips: pick the
one you mean. A name several entities share says so and lets you pick one.
Words it can't place are **searched for by name**, and it lists them; one it
nearly places — a misspelt type or tag, `datsets tagged PII` — gets **Did you
mean “datasets”?**, a click to put right. What it leaves out it says, in
amber, rather than reading it as something else: an owner in a View with no
owner property, `without a steward` in a View with no such property (never
"whose name doesn't contain steward"), relationships nested more than 3 deep.
A reading that finds nothing says where its matches run out — **Nothing
matches past “…” — try** — with the fixes an empty answer offers, each applied
as **Enter** would.

**Enter** applies the question and runs it; **Esc** clears it; **↑** and **↓**
bring back earlier questions. Start with **and** — `and tagged PII` — to add to
the query rather than replace it (**The query becomes** says the result). A
question never adds to a connection: in Connections it replaces it. Over an
answer, with the builder folded away, the same bar sits above the results.

> **Note:** Ask is rule-based. It reads your View's own types, tags, properties
> and layers; nothing you type is sent to an AI service — unless you choose
> **Ask AI**, below.

**Ask AI.** Where the AI assistant is on, a question Ask can't place can be
written by the assistant instead: choose **Ask AI** (or press `⌘↵` /
`Ctrl+Enter`). It reads back the search it wrote and how many it finds, marked
*AI-drafted*, with any assumptions it made; when a word could mean more than
one thing here — *PII*, *owner* — it offers the readings, with their counts,
to pick from. **Enter** applies it as an ordinary search. Your question and the
View's vocabulary are sent to the model your administrator connected. See
[AI Assistant](/guide/ai-assistant#in-advanced-search).

### Building a query

An empty query card opens on filters: **Search by name, tag, type,
property…** suggests filters from this View's own data — its types, tags,
properties and their values — and **Add filter** lists every filter, grouped as
below. Pick one and it becomes a filter card. Beneath them, **Or ask in plain
words…** and the **recipes** (see [Recipes gallery](#recipes-gallery)) are two
more ways to start. Add more later with the same field under the cards, or
**+ and…** in **Sentence**:

| Category | Filters |
| --- | --- |
| **Text** | Name contains… · Qualified name contains… · Description contains… |
| **Structure** | Entity type is… · Root in view is… · In layer… · Inside Subtree |
| **Tags & properties** | Tag is… · Has property… · Property compares to… |
| **Graph shape** | No upstream lineage · No downstream lineage · No lineage edges · Has upstream lineage · Has downstream lineage · No links at all · No edges at all · Number of edges… |
| **Relationships** | Is directly inside… · Top-level container is… · Is inside… · Directly contains… · Contains, at any depth… · Feeds… · Is fed by… · Is linked to… · Connected through an edge type… · Something inside it feeds… · Is a named entity… · Inside a container named… |
| **Advanced** | Paths from A to B · Within N hops of… · Every entity · AND group · OR group · NOT group |

**In layer…** finds what the View places in one of its layers — by hand, by
the layer's rules, or with its container — picked from the View's layers by
name.

**Within N hops of…** finds everything a few edges from entities you name:
pick them by name, then the direction (**Either way**, **Downstream**,
**Upstream**), how many hops (up to 10), and through which edges, with an
edge filter if you need one. **Inside Subtree** picks its container by name
too, from anywhere in the View, on the canvas or not.

In **Form**, rows are joined with **AND**; click an **AND** between them to
match any row (**OR**) instead. Select several rows to **Group as AND / OR** on their own, or
add a **NOT group** to exclude what it matches. A group nested deeper than
the Form shows says so: **Edit in Code** opens it in **Code**, selected.
**Undo** and **Redo** step through your edits — `⌘Z` / `Ctrl+Z` and `⌘⇧Z` /
`Ctrl+Shift+Z` anywhere in the panel but a text field, which keeps its own —
and **New** starts again. The panel's **Clear** is one more step: **Undo**
brings the query back.

**A finished filter reads as one line** — *Type is Dataset*, *Is tagged
#Certified* — and each part you picked opens that filter's editor where it is.
The chevron, **Show all options**, opens the full card. A new or unfinished
filter opens as its card, and folds once it's complete and you move on.
Relationships, paths and edge counts keep their cards.

**Text filters** match **Contains**, **Starts with**, **Ends with**, **Is
exactly**, or a **Wildcard pattern** (`*sales*`, `sales*`, `*_raw`).
Matching ignores case.

**Property filters** read the property's values and choose how to compare
them — **Compare as** Text, Number, True/false or Date — so `15` compares as a
number and `2026-01-31` as a date. Change it when the guess is wrong. The
operators follow the type:

| Compare as | Operators |
| --- | --- |
| **Text** | is · is not · contains · does not contain · starts with · ends with · is one of · is none of · is empty · is not empty · is set · is not set |
| **Number** | equals · does not equal · is greater than · is at least · is less than · is at most · is between · is one of · is none of · contains · starts with · ends with · is set · is not set |
| **True/false** | is · is not · is set · is not set |
| **Date** | is on · is not on · is after · is on or after · is before · is on or before · is between · is within the last · is set · is not set |

A property that holds a list reads **has**, **has any of**, **has all of** and
**has none of**: a list matches when any of its values does. Text compares
ignoring case unless you tick **Match case**.

> **Tip:** *Missing values.* "owner **is not** alice" leaves out entities with
> no owner at all, unless you tick **Include entities without owner**. A **NOT
> group** around "owner **is** alice" includes them. **is empty** finds a
> missing value, blank text or an empty list; **is not set** finds only a
> missing one.

**Compare with another property.** For **equals**, **does not equal** and the
order operators, **Compare with** → **Another property** compares two
properties of the same entity: "datasets whose `freshnessHours` is greater than
their `slaHours`". Left to the guess, an order compares as numbers and equality
as text; **Compare as** says otherwise. An entity missing either property
doesn't match.

### Build it as a sentence

The query card shows the same query four ways — **Form**, **Sentence**,
**Code** and **Cypher** — and you can switch at any time; the card remembers
your choice. It opens in **Form**, the filter cards; **Sentence** is the guided
alternative.

The four are tabs at the top of the card, with **New**, **Save** and **Tag**
beside them. Below them: **Entities** or **Connections**, **Undo** and
**Redo**, **Auto** and **Run**. The header is there whether the query is empty
or not, so another editor — or Undo after **New** — is always a click away.

**Sentence** reads the query the way you'd say it: *Find* **datasets** *that
are tagged* **#PII** *and* **feed** **a dashboard**. Every highlighted word is
a token: click one to change it — a type, a tag, a value, a relationship's
verb, how far it reaches. A dashed **pick…** is something still to fill in.

- **+ and…** adds a line (any filter), **+ or…** an alternative, and **+
  that…** a condition on a relationship's relative.
- A line's **⋯** menu offers **Duplicate**, **Match any of…**, **Exclude
  these** and **Remove**.
- **all** or **any** after *Find* chooses whether every line must match or any
  one.
- What a sentence can't show — a number of edges, groups nested very deep —
  says **Edit in Code**, which opens Code mode with that part selected.

When the query has a relationship or a route, a **map** above the sentence
draws its shape — *Datasets* → *feed* → *Dashboard* — with each part's count.
Click a box or an arrow to change that part; **Map** folds it away.

**Form** shows the same query as cards, one per filter, with every option in
view.

### Counts as you build

Numbers arrive as you build, before anything runs:

- each **Sentence line** shows how many still match once it is added, read top
  to bottom like a funnel (hover for the line's own count);
- each box on the **map**, the **Ask** preview, every **recipe** and every
  **type chip** over the results shows its count.

A count reads **N+** while the View is still being counted. Counts need a
FalkorDB data source; elsewhere the numbers simply don't appear. On a very
large View, where a heavy line can take a while to finish counting, you can
turn them off under **Options → Live counts**: nothing is counted as you
build, and **Counts off · Turn on** above the sentence brings them back. A
line that can't be counted says why: **Counted once it is filled in**,
**Routes are found when the search runs**, or **Too many steps to count —
only “at least one” at the top of the search goes past 3**.

### When nothing matches

When a query would find nothing, the Sentence view marks the line where the
matches run out — **Nothing matches from here** — before anything runs, and
offers up to three fixes, each counted, one click to apply: **Without** the
line, **Match any condition, not all**, **Look up to *N* hops away**, **Any of
them, not every one**, **Contains *…*, not exactly**, or **Search the whole
view**. An empty answer over the results leads with the same line and fixes,
whichever builder you use.

### Relationships

A **relationship** filter finds entities by the entities connected to them:
"datasets **directly inside** a domain", "tables that **directly contain** a
column tagged PII", "jobs that write a PII dataset", "anything that **feeds** a
dashboard within three steps". Pick one under **Add filter → Relationships**.
The card reads as a sentence — **[verb ▾] [at least one ▾]** — with the related
entity's own conditions under it.

- **The verb** says how the entity you're finding relates to the other one.
  - *In the hierarchy*: **Is directly inside** (its container, one level up),
    **Is inside** (any container above it), **Sits under** (its top-level
    container), **Directly contains** (what it holds, one level down) and
    **Contains** (anything inside it, at any depth).
  - *Connected*: **Feeds** (what it feeds, through lineage), **Is fed by**
    (what feeds it) and **Is linked to** (any link, either way).
- **How many** — **at least one** matches, **no** one does, **only** (every
  one does — and there is one), or **a number of** them (at least, more than,
  exactly … *N*).
- **The related entity's conditions** — pick its types, or **Add a condition
  on them**: anything a query can say goes there, other relationships included,
  up to three relationships deep — "feeds a dashboard that **is directly
  inside** *Finance*". With no condition, any related entity will do: **no** ·
  **Is fed by** finds entities nothing feeds.

**More options** opens the rest:

- **Steps** — for lineage and links: **1 step**, **Up to 2**, **Up to 3**, and —
  for **at least one** at the top of the search — **Up to 5** and **Up to 10**;
  or a **Custom range**. For the hierarchy, **Levels**: up to 3, or **Any
  depth**.
- **Through** — **Lineage**, **Any link** (every edge type but the hierarchy's —
  lineage, and the edges to tags, glossary terms, jobs and the rest; rollups
  aside) or **Edge types**, picked from the data source's own — each shows the entity types it
  joins, grouped by kind, the ones this data source holds first. Any link or
  edge types turn **Feeds** and **Is fed by** into **Is linked to**, outgoing or
  incoming: an edge's direction isn't always the data's.
- **Direction** — through any link or edge types: **Outgoing**, **Incoming** or
  **Either way**.
- **Only follow edges where…** — conditions every edge walked must meet, such
  as `confidence` at least 0.8 or `mode` is `stream`. For a property an edge
  keeps among its own user properties, the choices are **is set**, **is not
  set**, **is**, **is not**, **is one of** and **is none of**.

**Following lineage far.** A relationship is tested from each candidate up to
3 steps. Past that, one asking for **at least one**, at the top of the search —
not under an OR group or a NOT group, and not inside another relationship — is
walked from its far end instead, up to 10 steps: from the entities it names
(with what's inside them, their parent or children, or every container above
them), or — one such relationship a search — from everything its far end
matches across the data source. A far end matching more than 200,000
entities, or a walk reaching more than 500,000, is refused in plain words:
narrow the far end, or follow fewer steps. For **no**, **only** or a count
that deep, write it in [Cypher](#your-own-cypher).

**Edges and their counts.** Under **Graph shape**, **No upstream lineage**,
**No links at all**, **No edges at all** and the rest find entities by the
edges they have, and **Number of edges…** counts them — *more than* *5* edges
through *Any link*, *Incoming*. Each counts through **Lineage**, **Any link**,
**Any edge** (the hierarchy's included), **Containment** or **These edge
types…**.

**Name an entity instead of using its URN.** **Is a named entity…** and
**Inside a container named…** take a path of names from the top —
`Country / United Kingdom` — and say as you type how many entities it names
(**1 entity**, **3 entities**, **not found**). `**` stands for any number of
levels (`Country / ** / London`), and starting with `**` finds a name anywhere
in the View (`** / orders`). Because names mean the same everywhere, a saved
search or rule that uses them keeps working when it moves to another View or
environment. A path that names several entities uses all of them; one that
names nothing matches nothing.

**Inside a container, anywhere in the query.** At the top of the query,
**Inside a container named…** (or **Inside Subtree**) limits the whole search
to that container. Under an **OR** or a **NOT** group, or as a relationship's
condition, it tests each entity instead: the container itself, or anything
below it, up to 12 levels down (fewer if the View is shallower). So
*fact_orders' family* — `fact_orders`, everything inside it and every
container above it — is an **OR** group of **Inside a container named…**
`** / fact_orders` and **Contains, at any depth…** with **Is a named
entity…** `** / fact_orders`; in Code,
`inside @"**/fact_orders" OR descendant(@"**/fact_orders")`.

**Paths from A to B** lists the routes between two ends, each end entities you
name or **Any entity where…** a condition: "every route from a topic to a
dataset, through edges in stream mode". The results become the routes. With an
end a condition, routes go up to 4 hops; with both, 3.

**A generic ontology.** Many data sources model little more than *Category*
**has** *Entity* **has** *Entity*, as deep as it goes, and one generic lineage
edge — `LINEAGE`, `FLOWS_TO` — between any two entities at any level. The data
source's ontology says which edge types are the hierarchy and which are
lineage, so every relationship above works the same there:

| Question | Code |
| --- | --- |
| Every leaf — an entity that holds nothing | `no child()` (or `noOutgoing[containment]`) |
| Exactly five levels below a category | `ancestor*5(type:Category)` |
| Everything under the category *Finance*, at any depth (up to 20 levels) | `ancestor(@"Finance")` |
| Leaves with a direct `LINEAGE` edge into the *Sales* layer | `no child() outgoing["LINEAGE"](layer:"Sales")` |
| Leaves in the *Finance* layer feeding any other layer, one step | `layer:"Finance" no child() feeds(NOT layer:"Finance")` |
| Categories one of whose leaves feeds the *Sales* layer | `type:Category descendant(no child() feeds(layer:"Sales"))` |

A condition can't point back at an entity's own layer, so "into another layer"
names it, as above; to ask it of every layer at once, join one such condition
per layer with OR.

### Connections: the edges themselves

A relationship finds *entities* by what they're linked to. **Connections** finds
the *edges*: every relationship from the entities you describe to the ones you
describe next — "every edge from a string field called bob to anything whose
parent's family is smith", "every edge from `fact_orders`, or anything inside
it, into the Reporting layer". Each answer is one edge, with both of its ends
and the containers each sits in.

Switch **Find** in the query card's first row from **Entities** to
**Connections**: your conditions become **From**, and switching back brings
them back. Then say where the edges end (**To**) and which edges count
(**Through**: **Any link**, **Lineage**, **Containment**, **Any edge** or
**These edge types…**; **From → To** or **Either way**; and **Only edges
where…**). Each end is an ordinary query of its own and shows its live count.
The results list each edge; the canvas lights the lines that carry them, each
badged with how many it carries; Search Studio, **Export** and the **Library**
take them too. A Connections search finds direct edges, one edge from a From
match to a To match (see [Limits](#limits)), and it can't be made into a
display rule.

**[Finding Connections](/guide/finding-connections)** walks through a first
search step by step, with pictures; gives worked examples in the Form, Ask and
Code, among them
[everything coming into one thing](/guide/finding-connections#everything-coming-into-one-thing)
and [the hierarchy at either end](/guide/finding-connections#up-and-down-the-hierarchy);
explains what the canvas shows, actual connections and rolled-up lines alike;
and says what to do when nothing matches.

> **Note:** Both ends read the values each entity keeps as its own. A value kept
> only inside an entity's raw properties JSON doesn't match at either end — the
> same as in a relationship's condition.

### Code mode

Switch the query card to **Code** to type the query instead. Every mode edits
the same query, so you can move between them freely, and the card reopens in
the mode you used last. Press `⌘↵` / `Ctrl+Enter` (or click
away) to apply, and `Esc` to undo your edit.

The editor helps as you type:

- **Colours** show how each word is read — a keyword, a property, a value, a
  relationship — and a red underline marks where a query stops making sense,
  with the reason below it.
- **Suggestions** (or `Ctrl+Space`) offer what fits where the cursor is:
  - after a property's name, every operator, in the Form's words: `IN (…)`
    *is one of*, `NOT IN (…)` *is none of*, `BETWEEN … AND …` *is between*,
    `WITHIN LAST …`, `IS SET` and the rest. They open by themselves after a
    property this View lists; after any other name, start typing the operator
    (`IN`, `IS`, `NOT`…) or press `Ctrl+Space`. After `name` or `description`
    they're the text operators, and after `type`, `IN (…)`;
  - a property's values after `owner =` and inside `tier IN (`, each list
    leaving out the values already in it, and entity types inside
    `type IN (`;
  - how long after `WITHIN LAST`, and the endings a comparison takes
    (`AS TEXT`, `MATCH CASE`, `INCLUDING MISSING`), only where they change
    what it means;
  - entity types after `type:`, tags after `tag:`, layers after `layer:`,
    other properties inside `{`, edge types inside `outgoing[` and `to[` (each
    with the entity types it joins), `.via(…)` after a relationship and edge
    properties inside it, entities by name after `@"`, and after `from(…)`
    where the edges go.

  They come from this View's own data, and an edge type the data source
  doesn't know is underlined as you type. A value with spaces or quotes in it
  is written in quotes when you pick it (`type:"data product"`), and a layer
  whose name is several words is offered while you type it, quoted or not.
  For *status is one of Active, Demised or Suspended*, type `status `, pick
  **IN (…)**, then pick each value as it's offered:
  `status IN (Active, Demised, Suspended)`.
- **Reads as** says the query in words, and lists any words that will be
  searched as plain text in names.
- **Examples** insert a ready-made condition at the cursor; a connection
  takes the whole query's place.
- **Selecting** works as in any code editor — double-click a word, drag, select
  all, copy and paste — and takes whole conditions too: double-click the word a
  condition starts with (`tag` of `tag:PII`, `outgoing`, `NOT`, a property's
  name) to select all of it, or press `⌘I` / `Ctrl+I` to select the condition
  around the cursor, then its group, then the whole query.

A query that doesn't read is never applied: the one you had stays until you fix
it.

| You type | It means |
| --- | --- |
| `customer` or `"customer orders"` | Name contains the words |
| `qname:finance.sales` · `desc:revenue` | Qualified name / description contains |
| `type:dataset` · `type IN (dataset, dashboard)` | Entity type is one of |
| `tag:PII` · `tag:PII OR tag:GDPR` | Has the tag / either tag |
| `has:owner` · `has:owner*` · `has:*owner*` | Has a property named exactly / starting with / containing |
| `rowCount > 1000` · `rowCount >= 0` · `rowCount != 0` | Number comparison |
| `owner CONTAINS fin` · `STARTS WITH` · `ENDS WITH` · `NOT CONTAINS` | Text comparison on a property |
| `tier IN (gold, silver)` · `tier NOT IN (bronze)` | One of / none of |
| `rows BETWEEN 10 AND 20` | Both ends included |
| `labels CONTAINS ALL (pii, gold)` | A list holding every value |
| `owner IS SET` · `IS NOT SET` · `notes IS EMPTY` · `IS NOT EMPTY` | Presence |
| `updatedAt WITHIN LAST 30 DAYS` · `WITHIN LAST PT12H` | Relative dates |
| `noUpstream` · `noDownstream` · `noLineage` · `hasUpstream` · `hasDownstream` | Lineage shape |
| `noIncoming` · `noOutgoing` · `noLinks` · `noEdges` · `hasIncoming` · `hasOutgoing` | No incoming link · no outgoing link · no link at all · no edge at all · at least one link in · out |
| `noIncoming[DEFINED_BY]` · `noIncoming[any]` · `noEdges[containment]` | The same through these edge types, or a class: `[lineage]`, `[links]`, `[any]`, `[containment]` |
| `edges(out) > 10` · `edges[PRODUCES](in) >= 2` | How many edges, which way (`in`, `out`, `both`): links unless brackets say otherwise |
| `"Asset Owner" = Bob` | A property name with spaces, quoted |
| `freshnessHours > {slaHours}` | Compared with another property of the same entity (`=`, `!=`, `<`, `<=`, `>`, `>=`) |
| `layer:Raw` · `layer:Reporting layer` · `layer:"Reporting layer"` | In that layer, as the View places it. A name of several words needs no quotes when the View has a layer called that; quoted, it always reads whole |
| `… AS NUMBER` · `… MATCH CASE` · `… INCLUDING MISSING` | After a property comparison: its type, case-sensitivity, and whether entities without the property match |
| `a AND (b OR c)` · `NOT tag:PII` · `!tag:PII` | Grouping; words side by side mean AND |
| `parent(type:domain)` · `root(@"Country")` · `ancestor(region = EMEA)` | Its parent is a domain · its top-level container is *Country* · any container above it has region EMEA |
| `child(type:column tag:PII)` · `descendant*..3(tag:PII)` | It contains a PII column · something PII up to three levels down |
| `fedBy(type:topic)` · `feeds*..3(type:dashboard)` · `linkedTo(type:glossaryTerm)` | Fed by a topic · feeds a dashboard within 3 steps · linked to a glossary term by any edge but the hierarchy's, either way |
| `outgoing[PRODUCES](type:dataset)` · `incoming()` · `linkedTo[lineage]()` | Through these edge types, outgoing · through any link, incoming · through lineage, either way |
| `every child(description IS NOT EMPTY)` · `no fedBy()` | Every one matches (and there is one) · none does |
| `count(child(type:column)) > 100` | How many relatives match |
| `fedBy(…).via(confidence >= 0.8)` | Every edge walked meets the condition |
| `@"Country/United Kingdom"` · `inside @"Country/**/London"` | The entity named by that path · anything inside it (`\/` is a slash in a name, `\\` a backslash) |
| `from(type:dataJob) to(type:dataset)` | A [connection](#connections-the-edges-themselves): the edges from a job to a dataset, any link, the way each edge points — the whole query |
| `from(…) to[PRODUCES](…)` · `to[lineage](…)` · `to[containment](…)` | Through these edge types, or a class: `[lineage]`, `[links]`, `[any]`, `[containment]` |
| `from(…) linkedTo(…)` · `from(…) to(…).via(confidence >= 0.8)` · `from() to(layer:Gold)` | Either way · every edge meets the condition · an empty end is any entity |

A relationship word counts only when `(` follows it directly — after its
`[edge types]` and `*steps`, if any: `root cause`, `feeds data` and
`parent (x)` are still a search for the words. Steps read like Cypher: `*2`
(exactly two), `*..3` (one to three), `*2..4`, and `*2..` for two levels or
more up or down the tree. Edge types read in any case — `outgoing[produces]`
finds the data source's `PRODUCES` — and one it doesn't have is refused,
naming the nearest it does. An edge type named like a class — `LINEAGE`,
`LINKS`, `ANY`, `CONTAINMENT` — goes in quotes, `outgoing["LINEAGE"](…)`: bare,
the word is the class. A named edge type prints with `outgoing` or
`incoming` rather than `feeds` or `fedBy`: an edge's direction isn't always the
data's. The older words read as they always have: `upstream`, `downstream` and
`neighbor` are `fedBy`, `feeds` and `linkedTo[lineage]`, and **Code** prints
them in the new words.

A connection is the whole query: `NOT from(…)`, or one beside other conditions,
is refused — put those conditions in its ends. `linkedTo` right after
`from(…)` is its far end, either way; anywhere else it is a relationship.
`from (…)` or `to (…)` with a space is refused with a hint rather than searched
for as words, and `to*..3(…)` is refused too: a connection is one edge.

Anything the words can't spell — within N hops, a path, a depth-limited
subtree — appears as its own JSON, such as `{"kind": "withinHops", …}`, and
you can paste JSON there yourself. A quoted value always stays text:
`code = "007"` looks for the text `007`, not the number 7.

### The Cypher tab

**Cypher** shows the query in words and the Cypher it runs as — exactly what a
search sends — with its bound parameters and any notes from the compiler under
**Engine details** (folded for Business, open for Technical).
**Copy with values** gives the statement with its values written in, so it runs
as it is anywhere Cypher runs. A data source that isn't searched as Cypher says
so instead.

### Your own Cypher

If you may query the View's data source, the Cypher tab also offers **Edit and
run**: write your own read-only Cypher and run it on the data source, on
FalkorDB and Neo4j. It starts from the search's Cypher with its values written
in, so changing one thing and running it is the first thing it offers.

1. Choose **Edit and run**, change the query (or write a new one), and pick
   **Rows** (50, 200 or 1,000) and **Time** (5, 10 or 30 seconds).
2. Press **Run** (`⌘↵` / `Ctrl+Enter`). **Cancel** stops it.
3. Read the answer as a table. A node, an edge or a path is a chip that opens
   to its properties; a map or a list opens to its entries. The footer says how
   many rows came back and, when the answer was cut, why: more rows matched, or
   it was too large to show whole.
4. **Highlight on canvas** lights up the entities the answer names (any column
   holding nodes, or their `urn`). **Clear highlight** puts them out.

Things to know:

- **It reads the whole data source**, not only this View — including entities
  the View leaves out and internal bookkeeping such as rollup edges.
- **It only reads.** A query that would write, change the database, read files
  or URLs, call a plugin (`apoc.*`, `gds.*`) or use `$parameters` is refused
  before it runs, and the place in the query is underlined. `CALL` takes only
  the schema listings (`db.labels()`, `db.relationshipTypes()`,
  `db.propertyKeys()` …) and the full-text and vector index queries.
- **Every run is recorded** in the workspace's activity log, with its query,
  including the ones that are refused.
- **A run is never repeated for you.** If it fails, run it again yourself.
- On a **draft**, **Edit and run** is off: native queries read the published
  graph. Switch the View to main.

Who may: everyone whose role reads the workspace's data sources, through the
native query permission (`workspace:native-query:read`) an administrator can
remove from a role; and someone a View is shared with directly, when the share
has **Query data** on (see
[Let someone query the data source](/guide/managing-views#let-someone-query-the-data-source)). How it is kept safe is
in [Native read-only queries: security](/docs/native-queries).

### Running

**Auto** (the switch beside **Run**, on by default) runs the query a moment
after each complete edit; switched off, the query waits for **Run** — handy
while you build a large query. Rows you haven't finished are left out of the
run, never guessed at.

### Recipes gallery

**Recipes** are ready-made questions, grouped by what you set out to do:
**Impact**, **Root cause**, **Governance & PII**, **Documentation gaps**,
**Ownership**, **Cleanup** and **Discovery**. Each is put in your View's own
words — *Datasets without an owner*, *Everything tagged PII or GDPR* — and
says how many it finds; one naming a type, tag or property the View doesn't
have isn't offered.

The empty query card starts with one per intent — its first ready to run, or
else one to fill in (**All *N*** shows the rest); **Library → Recipes** and an
idle **Search Studio** show them all. A recipe ready to run runs at once. One
with something to fill in — *Everything one entity feeds*, *Find something by
name* — says **fill in** and opens the query at that blank. One that finds
nothing in this View says **none in this view**. Picking a recipe replaces
your current query.

**Discovery** includes a [Connections](#connections-the-edges-themselves)
search, *What flows from Bronze to Gold*: the lineage edges from the View's
first layer to its second, edge by edge.

---

## Working with results

The **match bar** above the results says how many entities match and how long
it took (*432 ms*, *8.6 s*, *1:23*), and holds the canvas controls:

| Control | What it does |
| --- | --- |
| **‹ 3 of 47 ›** | Step through the matches (`J` / `K`); `Enter` flies the canvas to the current one |
| **Highlight** | Pulse the matches and dim everything else; their containers stay bright |
| **Isolate** | Show only the matches and the containers they sit in |
| **Hide** | The reverse — hide the matches, keep the rest (great for gaps: "has owner" + Hide) |
| **Frame** | Fit the canvas to every match |
| **Export** | Download every match as CSV or NDJSON (below) |
| **×** | Clear the results and the highlights |

The canvas keeps your matches highlighted after you close the panel, until you
clear the search or switch View. Collapsed containers show **N matches inside**.

A match found through a lineage relationship offers **How it matches**: the
routes from it to the relatives it was matched by, drawn as paths. **Back to
results** returns to the search they explain.

Below the bar, matches are grouped (by layer in a Context View, by parent on
the other canvases). A group's **Search inside this group** adds an *Inside
Subtree* filter for it. **Load more** fetches the next thousand; **Load all**
keeps going until every match is listed, for up to 10,000 matches. Past that it
offers **Export all *N*** instead, which writes every match to a file in one
pass rather than scanning the View again for every thousand. A page waits out
a graph store that can't answer just then. One that still fails says why, and
**Try again** asks for it once more. The matches already listed stay.

The answer refines the query, not just the list:

- **Narrow to** chips, when the matches are of several types, keep one type —
  each with its count — and **×** on a chip leaves that type out.
- The **breadcrumb** on a match — the containers it sits in — narrows to
  **inside** the one you click.
- A match says **why it matched**: the words it contains, or, when the query
  asks for any of several things, which of them it **meets**.

Each of these changes the query itself, so **Undo** takes it back.

On a very large View the first answer arrives quickly and keeps filling in.
The match bar reads ***N* found · scanning 45% · 1:23**: what it has found so
far, how far through the View it is, and for how long. Nothing needs clicking.
After 20 seconds with nothing new it adds **The graph is busy — still
working.** **Stop** ends the scan where it is, and what it found stays.
**Resume** picks it up again without reading anything twice.

If the graph store restarts, fails over or stops answering during a search,
the search waits it out for up to 3 minutes, asking again less often as it
goes, then carries on where it was. Past that it reads **Paused: the graph
didn't answer for a few minutes**, with what it found so far and **Resume**.
A search the server couldn't finish says **Search failed**, with why, and
**Try again** runs it again.

The count is exact once the scan finishes, with one exception. If one entity
and what's inside it, or one entity's edges, can't be read in the longest time
a request allows, or reading it keeps cutting the connection to the graph
store, the search leaves that part out rather than fail. The count then reads
**at least *N***, and a note under the bar names what was left out.

### Exporting matches

**Export** writes every match — however many — to a **CSV** (opens in any
spreadsheet) or **NDJSON** file. Each row starts with the URN, name, type and
qualified name; add up to 200 property columns from the View's properties. The
file is prepared on the server and downloads when it's ready. (No **Export**?
Your administrator has turned off **Export graph data**.) Every match is in the
file however the graph store is set up: no read asks for more rows than it
sends in one reply.

### Narrowing the canvas to the matches

On a Context View, **Narrow…** on the results bar opens the canvas's Narrow
window with the search's matches as the starting points. There, choose how far
they reach: what is inside them, or what they feed and are fed by. Choose too
whether to look for matches **In this view** or across the **Whole data
source**. The canvas then shows only those entities. **Isolate** shows only the
matches and their containers; Narrow can take in what the matches reach as well.
A link to the narrowing carries the search, so whoever opens it sees the
matches as they are then. See
[Show only some entities and what they reach](/guide/exploring-graph#show-only-some-entities-and-what-they-reach).
Narrow is a preview your administrator turns on.

### Changing a property on the matches

In a draft, **Edit properties…** on the results bar changes a property on
every match — however many, on every page, not only the ones loaded — on your
draft: set it, fill it where it's missing, rename it, copy it to a new name or
remove it. In Search Studio, pick rows and choose **Edit properties…** to change
only those. See
[Change a property across the graph](/guide/editing-in-a-draft#change-a-property-across-the-graph).

### Keeping the matches as a view

On a Context View, **Save as view…** on the results bar keeps the search's
matches as a view of their own: a *subset view*. It stores the search, not the
matches, so it is made at once, holds any number of them, and shows what
matches each time it opens. It is shared like any view. Each match keeps its
place: it is in the layer the view puts it in, whether you found it by name, by a
property or by a tag. It can keep what the matches reach too: everything inside
them, what contains them, and one lineage step either way. **Keep it · As a
list** keeps them as a list of members instead. For more reach, **Narrow
first** and save from the narrowing. A
search that can't be kept says why on the button: for example, one that follows
lineage more than one step. See
[Subset views: a search's matches as a view](/guide/managing-views#subset-views-a-searchs-matches-as-a-view).
Subset views are a preview your administrator turns on.

### Questions from the canvas

Right-click an entity in a Context View to ask about it without building
anything: **Everything inside this**, **Its children**, **What feeds this**,
**What this feeds** (each three hops; change it in the row), **What’s linked to
this** (its tags, glossary terms, jobs — any link, either way), or **Routes
from this to…**, which opens the builder for you to say where to. On a container —
a table, a schema, a domain — the lineage questions take in everything inside
it, since a dataset's lineage often runs through its columns: **What this
feeds** is what it, or anything in it, feeds. With several
entities selected, right-click one of them for **What all *N* feed** and **What
feeds all *N***. Each opens the panel on an ordinary query you can refine,
save or turn into a rule.

---

## Search Studio

**Search Studio** opens the panel out over the canvas, with room to work:
**Open Search Studio** (⤢) in the panel's header, `E` in the panel, or
**Open Search Studio** in the command palette. It shows, side by side:

- **The query** — the same card: Ask, Sentence and map, Form, Code or Cypher.
- **The results** — the match bar, and the matches as a **Table** (name, type,
  where, matched because) or as **Cards**. Tick rows to act on them together:
  **Frame on canvas**, **Keep only these** (up to 64), **Leave these out**, or
  **Copy names**. A row's **Reveal** shows it on the canvas.
- **What the view holds** — its **Types**, **Tags** and **Properties** (with
  their commonest values), each counted exactly. Click one to add it to the
  query; in Cypher it is copied instead, ready to paste.

Narrower than 1,280 px the third pane becomes a drawer (**Show what the view
holds**); narrower than 1,024 px the three become tabs. **Esc** or **Back to
the panel** returns you, and **Reveal** and **Frame** step out of the way to
show the canvas. Before anything runs, the results pane offers every recipe.

---

## Saving and sharing searches

Every search you run is kept in **Library → Mine** automatically (the last ten
per View; pin one to keep it). To keep one on purpose, choose **Save** on the
query card:

| Save for | Where it lives | Who sees it |
| --- | --- | --- |
| **Everyone on this view** | The View's library, on the server | Everyone who can open the View. Only people who can edit the View can save here |
| **Just me** | This browser | You, in this browser only — it isn't synced or exported |

The **Library** chip opens every place at once, with one filter box over
them:

- **Mine** — your recent, pinned and named searches. **Save with a name**
  (bookmark), **Share with everyone on this view** (if you can edit it),
  **Pin**, **Remove**.
- **This view** — the searches saved for everyone. Click one to run it.
  People who can edit the View see **Remove**, which asks once more — it
  removes the search **for everyone**.
- **Other views** — your own named searches from other Views, then the
  searches saved for everyone on this workspace's other Views that you can
  open, View by View: those over this View's data source first, and one over
  another data source says its names and types may differ here. Click one to
  run it here; people who can edit this View can **Copy to this view** (a name
  already taken becomes *Name (from View)*).
- **Recipes** — ready-made questions in the View's own words (see
  [Recipes gallery](#recipes-gallery)).

Every saved search, in any tab, also has **Download** (it saves as a file of
its own — see below) and, for people who can edit the View, **Make a display
rule** ([below](#from-a-search-to-a-display-rule)).

A saved search keeps its **filters**. It doesn't keep the scope or options you
ran it with: loading it runs it the way the panel runs every search.

### Library files

The footer of the **Library** holds the View's whole library — its saved
searches **and** its [display rules](/guide/display-rules) — as a file:

- **Open file…** runs a search from a file: one saved with **Download**, a
  search's own JSON (`*.search.json`, as the API takes it) or a single
  condition. A library file of several opens in **Import library…** for people
  who can edit the View.
- **Export library** downloads `<view name>.library.json`. Anyone who can open
  the View can export it.
- **Import library…** (people who can edit the View) brings a library file in.
  Choose how it lands — **Add what's new**, **Add everything** or **Replace** —
  and you see, item by item, what will be added, what's already here and what
  can't be imported, before anything changes.

**Download** on one saved search writes `<search name>.library.json`: a
library file holding just that search, its name and description kept. It
opens with **Open file…** in any View, or imports like any library file.

The same actions sit at the bottom of the Property Manager's **Display rules**
tab. To put one library on every View of a data source, see
[Publishing a pack to a data source](/docs/feature-search-and-rules-reference#publish-a-pack-to-every-view-of-a-data-source).

---

## From a search to a display rule

**Tag** on the query card turns the query into a
[display rule](/guide/display-rules): every match gets a coloured chip on the
canvas, for everyone who opens the View. It needs at least one complete filter
and permission to edit the View. A rule can't use *Within N hops*, a *Path*, or
a lineage relationship of more than one hop, and can't be a Connections search,
which finds edges, not entities.

From the **Library**, **Make a display rule** (the tag) on any saved search —
this View's, another View's or your own — opens the rule editor on it, named
after it, without loading it first. The editor counts what it would tag as you
go, and says before you save if the search is one a rule can't be.

---

## Keyboard shortcuts

| Keys | Where | Does |
| --- | --- | --- |
| `/` | Anywhere on the canvas | Jump into the search box |
| `⌘⇧F` / `Ctrl+Shift+F` | Anywhere on the canvas | Open or close the Advanced Search panel |
| `↑` `↓` `Home` `End` | Search box list | Move through the matches |
| `Enter` | Search box | Reveal the highlighted match (or search now) |
| `⌘↵` / `Ctrl+Enter` | Search box | Open the panel with this query |
| `Esc` | Search box | Close the list; press again to clear the search |
| `J` / `↓` · `K` / `↑` | Panel (outside a text field) | Next / previous match |
| `⌘Z` / `Ctrl+Z` · `⌘⇧Z` / `Ctrl+Shift+Z` | Panel (outside a text field) | Undo · redo a change to the query |
| `Enter` | Panel (outside a text field or button) | Reveal the current match on the canvas |
| `E` | Panel (outside a text field) | Open Search Studio |
| `Esc` | Search Studio | Back to the panel (closes an open picker first) |
| `Enter` · `Esc` | Ask bar | Apply the question and run it · clear it |
| `↑` `↓` | Ask bar | Bring back earlier questions |
| `←` `→` (`Shift` for more) · `Home` `End` | The panel's edge | Narrow or widen the panel · narrowest or widest |
| `⌘⇧P` / `Ctrl+Shift+P` | A Context View | **Ask about this view** · **Open Search Studio** |
| `⌘↵` / `Ctrl+Enter` | Code mode | Apply what you typed |
| `Esc` | Code mode | Undo your edit (closes the suggestions first) |
| `Ctrl+Space` | Code mode | Show suggestions |
| `⌘↵` / `Ctrl+Enter` | Your own Cypher | Run it |

---

## Recipes

Each recipe gives the clicks and the Code-mode text. Adjust the property names
to your data — the **Properties** tab of the Property Manager lists every
property the View's entities carry, with how many have it. Ready-to-run JSON
versions live in `docs/examples/search-and-rules/` in the repository.

**A table by name, in one domain.** Name contains `orders`, then choose
**Search inside this group** on the domain's group (or add **Inside
Subtree**).

```text
orders type:dataset
```

**Everything tagged PII.** Tag is… `PII` (pick `GDPR` too to match either).

```text
tag:PII OR tag:GDPR
```

**Datasets without an owner.** Entity type is `dataset`, then **Property
compares to…** `owner` **is empty**. Or start from the *Datasets without an
owner* recipe.

```text
type:dataset owner IS EMPTY
```

**Big datasets.** Entity type is `dataset` and `rowCount` **is at least**
`1000000`.

```text
type:dataset rowCount >= 1000000
```

**No lineage in or out.** Entity type is `dataset` and **No lineage
edges**. Swap in **No upstream lineage** for sources nothing feeds.

```text
type:dataset noLineage
```

**Changed in the last month.** `updatedAt` **is within the last** 30 days.

```text
type:dataset updatedAt WITHIN LAST 30 DAYS
```

**PII outside the certified zone.** Tag is `PII`, plus a **NOT group** holding
Tag is `Certified`.

```text
tag:PII AND NOT tag:Certified
```

**Everything three hops downstream of a table.** Right-click the table and
choose **What this feeds**, or **Add filter → Relationships → Is fed by…**,
pick **Is a named entity…** as its condition and type the table's path:

```text
fedBy*..3(@"Sales/orders")
```

**Datasets in a domain, by its name.** **Inside a container named…**
`Sales`, then Entity type is `dataset`.

```text
inside @"Sales" type:dataset
```

**Tables with a PII column.** Entity type is `table`, then **Directly
contains…** with Tag is `PII` as its condition.

```text
type:table child(tag:PII)
```

**Tables where every column is described.**

```text
type:table every child(type:column description IS NOT EMPTY)
```

**Wide tables.** More than 100 columns:

```text
type:table count(child(type:column)) > 100
```

**What feeds a dashboard, through trusted edges.**

```text
feeds*..3(type:dashboard).via(confidence >= 0.8)
```

**Everything fed from inside one country.** Fed by something, within two
hops, whose container somewhere above is *Country / United Kingdom*:

```text
fedBy*..2(ancestor(@"Country/United Kingdom"))
```

### Links and edge types, worked through

Each gives the question, the Form clicks and the Code-mode text. Swap the
types, tags, edge types and properties for your data's own.

**Jobs that write a PII dataset.** Entity type is `dataJob`, then **Add filter
→ Connected through an edge type…**: pick **Produces** and **Outgoing**, and
under it Entity type is `dataset` and Tag is `PII`.

```text
type:dataJob outgoing[PRODUCES](type:dataset tag:PII)
```

**Datasets no job writes.** Entity type is `dataset`, **Connected through an
edge type…** with **Produces** and **Incoming**, then **no**.

```text
type:dataset no incoming[PRODUCES]()
```

**Glossary terms nothing is defined by.** Entity type is `glossaryTerm`, then
**Graph shape → No upstream lineage**, and under **Through**, **These edge
types…** → **Defined by**: the row now reads *No incoming Defined by edges*.

```text
type:glossaryTerm noIncoming[DEFINED_BY]
```

**Datasets with no edges at all.** Not a tag, not a glossary term, not a
container: **No edges at all**.

```text
type:dataset noEdges
```

**Datasets linked to anything in Finance.** **Is linked to…**, and under it
**Inside a container named…** `Finance`.

```text
type:dataset linkedTo(inside @"Finance")
```

**Dead ends that still carry a glossary term.** **No downstream lineage**,
then **Is linked to…** with Entity type is `glossaryTerm`.

```text
type:dataset noDownstream linkedTo(type:glossaryTerm)
```

**Schemas with a table that feeds a Finance dashboard.** Entity type is
`schema`, then **Something inside it feeds…**; under **Feeds**, Entity type is
`dashboard` and **Is inside…** with **Is a named entity…** `Finance`.

```text
type:schema descendant(feeds*..3(type:dashboard ancestor(@"Finance")))
```

**Domains with no unowned dataset.** **Contains, at any depth…**, set **no**,
and under it Entity type is `dataset` and `owner` **is not set**.

```text
type:domain no descendant(type:dataset owner IS NOT SET)
```

**Dashboards fed, within six steps, by an uncertified source.** **Is fed
by…**, and under **More options** a **Custom range** of 1 to 6 steps — past 3,
at the top of the search, so it is traced from its far end. Under it, Entity
type is `dataset`, **No upstream lineage** and a **NOT group** holding Tag is
`Certified`.

```text
type:dashboard fedBy*..6(type:dataset noUpstream NOT tag:Certified)
```

**Columns derived from a PII column.**

```text
type:column fedBy*..3(type:column tag:PII)
```

**Jobs that write more than ten datasets.** **Connected through an edge
type…** with **Produces** and **Outgoing**, set **a number of** · **more than**
· `10`, and Entity type is `dataset` under it. To count the edges themselves,
**Graph shape → Number of edges…**: *more than* *10* edges through *Produces*,
*Outgoing*.

```text
type:dataJob count(outgoing[PRODUCES](type:dataset)) > 10
type:dataJob edges[PRODUCES](out) > 10
```

**Datasets past their freshness SLA.** **Property compares to…**
`freshnessHours` **is greater than**, then **Compare with** → **Another
property** and `slaHours`.

```text
type:dataset freshnessHours > {slaHours}
```

**Raw-layer datasets that feed the Reporting layer.** Entity type is
`dataset`, **In layer…** `Raw`, then **Feeds…** with **In layer…** `Reporting
layer` under it.

```text
type:dataset layer:Raw feeds*..3(layer:"Reporting layer")
```

**Through trusted streaming edges only.** On a **Feeds** or **Is fed by**
card, **More options → Only follow edges where…** `mode` is `stream` and
`confidence` is at least 0.8.

```text
fedBy(type:topic).via(mode = stream AND confidence >= 0.8)
```

**Beyond the builders: Cypher.** Comparing a column's data type with its
source column's needs two entities at once — write it in the
[Cypher tab](#your-own-cypher):

```cypher
MATCH (src:column)-[:FLOWS_TO]->(col:column)
WHERE src.dataType <> col.dataType
RETURN col.urn, col.dataType, src.urn, src.dataType
LIMIT 200
```

---

## Limits

| Limit | Value |
| --- | --- |
| Filters in one query | 64 |
| Nesting depth of groups | 6 levels |
| Filters directly inside one OR group | 24 |
| *Within N hops*, *Path* | Only at the top level (not inside OR or NOT, nor in a relationship's condition); one *Path* per query |
| Relationships inside relationships | 3 deep |
| Lineage hops in a relationship | 3; 10 for **at least one** at the top level — walked from the entities it names, or, one a search, traced from what its far end matches (at most 200,000 entities, reaching at most 500,000) |
| **In layer…** | A View that places at most 1,000 entities by hand, and no more layer rules than FalkorDB can follow quickly |
| Entities one name path names | 64 |
| Routes a *Path* lists | 128 |
| Saved searches per View | 500 (names unique in the View, up to 120 characters) |
| Recent searches kept per View | 10, plus any you pin |
| Export columns | 200 properties |
| Your own Cypher: rows | 200 by default, 1,000 at most |
| Your own Cypher: time | 10 s by default, 30 s at most |
| Your own Cypher: runs | 20 a minute per person; 2 at once per data source |
| Your own Cypher: query and answer | 20,000 characters; an answer of up to 8 MiB, each text value up to 2,000 characters and each list or map up to 100 entries |
| Counts as you build | FalkorDB data sources; not for a *Path*, or a filter not yet filled in |
| **Narrow to** chips | The 12 commonest types, counted when not every match is loaded |
| **Keep only these** (Search Studio) | 64 rows |
| Connections | Direct edges: one edge from a From match to a To match |
| Connections lit on the canvas | The first 2,000 loaded; under **On Hover** or **Adaptive**, the 1,000 lines drawing the most |
| A page of connections | 500 |
| **Load all** | 10,000 matches; past that, **Export all** writes them to a file |
| Waiting out a graph store that doesn't answer | 3 minutes, then **Paused** with **Resume** |

**Future scope: multi-hop connections.** A Connections search finds direct
edges. The edges of every route of up to *N* hops from a From match to a To
match — with conditions on the entities between, exact counts, paging and
highlighting — are planned, not built. Until then, a *Path* lists routes
between the entities it names, and a relationship such as **Feeds** within 3
steps tests reach.

---

## Troubleshooting

| What you see | Why | What to do |
| --- | --- | --- |
| **No matches**, but you know it's there | The property name or value differs from what you typed, or the entity is outside the View | Pick the property and value from the suggestions; check the scope menu; try **Entire data source** |
| A **draft**'s new entity isn't found | Search's matches come from the published graph; changes on a draft aren't searchable until they're published. Counts as you build, display rules and the Properties tab do follow the draft | Publish, or look in the draft's canvas directly |
| A display rule's count on a **draft** reads **About *N*** | The rule follows relationships, tests the View's layers or names an entity the draft changes, so its count is the published graph's — hover it for why | Publish to count it exactly, or count it without that part |
| "*This view has no boundaries yet, so searching for a word on its own…*" | A plain word over **Everything**, in a View that doesn't limit itself to any entities or types, would read the whole data source | Add a type, tag or property filter, or set **Look in** to **Name** |
| "*…only allowed in the top-level AND group*" | *Within N hops* or *Path* sits inside an OR or NOT group | Move it to the top level of the query |
| "*between needs a lower and an upper value*", "*give a duration like P30D*" | A value can't be compared the way the filter asks | Fix the value the message names |
| "*… names no entity*" under **No matches**, or **not found** on a name | A name path is spelled differently, or starts below the top | Start at a top-level entity and name each container on the way down, or start with `**` |
| "*… follows lineage 4 hops. Following more than 3 works for 'at least one' at the top of the query…*" | The relationship asks for none, every one or a count, sits under an OR or NOT group, or is inside another condition | Ask for **at least one** at the top of the query, follow at most 3 steps, or write it in Cypher |
| "*2 relationships in this query follow lineage more than 3 hops, and one may*" | Only one relationship a search is traced from what its far end matches | Follow the others at most 3 hops, or name their far ends (**Is a named entity…**) |
| "*More than 200,000 entities match the far end…*", "*… reaches more than 500,000 entities*" | A relationship followed past 3 hops starts from everything its far end matches | Narrow the far end (a type, a tag, a container), or follow fewer hops |
| "*Following lineage more than 3 hops works for a search that lists its matches, not for its group counts*" | Group counts (aggregations) can't follow a relationship that far | List the matches, or follow at most 3 hops |
| "*Edge type 'PRODUCE' isn't in this data source — did you mean PRODUCES?*" | The data source has no edges of that type: a typo, or a type from another data source | Pick it from **Edge types**, or use the name suggested |
| "*CONTAINS is a containment edge — follow it with Contains or Is inside…*" | A relationship names one of the hierarchy's edge types | Use **Directly contains**, **Contains**, **Is directly inside** or **Is inside** |
| "*No layer in this view is called “…”*" under the results | The layer filter names no layer of this View, so it matched entities whose stored layer has that name | Pick the layer from **In layer…** |
| "*2 layers in this view are called “…”*" | Two layers share the name | Rename one, or name the layer by its id |
| "*This view places … entities by hand…*", "*… too many for a layer filter to follow quickly*" | The layer filter follows the View's own placement, and this View's is too big to follow | Filter by type, tag or container instead |
| "*This link can't follow lineage or relationships*" | You opened the View through a share link | Open it as a member of the workspace |
| The count reads **N+** or the results say they stopped | The answer was still being counted when the time ran out | Run it again, or narrow it; **Load all** fetches every match |
| **The graph is busy — still working.** | Nothing new has come back for 20 seconds | Wait, or **Stop** and narrow the query. What it found stays |
| **Paused: the graph didn't answer for a few minutes** | The graph store was restarting, failing over or out of reach for longer than a search waits | **Resume** once it's back. The search carries on where it was |
| The count reads **at least *N***, with "*… couldn't be checked in time, so it was left out*" | One entity and what's inside it, or one entity's edges, couldn't be read in the longest time a request allows, or kept cutting the connection to the graph store | Everything else is counted. Narrow the query to leave that entity out, or run it again when the graph is less busy |
| **Save** offers only **Just me** | You can't edit this View | Ask someone who can, or share the search with them |
| "*A query named … is already saved*" | Names are unique in a View (ignoring case) | Choose another name |
| **Export** is missing | The **Export graph data** feature is off | Ask your administrator |
| No **Edit and run** on the Cypher tab | You may not query this data source, it isn't FalkorDB or Neo4j, or **Native read-only queries** is off | Ask an administrator for the permission, or the View's owner to turn on **Query data** on your share |
| "*… reads files or URLs, and native queries only read*", "*… writes to the graph …*" | Your own Cypher used something native queries refuse | Remove what the underlined place names |
| "*More rows matched — these are the first …*" | The answer had more rows than **Rows** allows | Raise **Rows**, or narrow the query |
| "*The answer was too large to show whole*", "*… needs more memory than one query may use*" | Whole nodes or long lists made the answer too big | Return properties (`n.name`) instead of whole nodes, or fewer rows |
| "*You've run a lot of queries in a short time*" | 20 runs a minute is the limit | Wait a moment |
| No counts beside the Sentence lines, recipes or Ask | **Live counts** is off, the data source isn't FalkorDB, or you opened the View through a share link | Turn on **Options → Live counts**, or run the query to see its count |
| **Searched for by name: …** under the Ask bar | Those words aren't a type, tag, property, layer or container the View holds | Rephrase with the View's own words, pick a reading, or keep the name search |
| **Nothing matches from here** on a Sentence line | That line leaves nothing of what the lines above it found | Apply one of the fixes beside it, or change the line |
| "*A connection is the whole query…*" in **Code** | `from(…) to(…)` sits in an AND, OR or NOT, or inside a relationship | Put the other conditions in its ends: `from(type:dataset tag:PII) to(…)` |
| "*Say where the edges go…*" in **Code** | `from(…)` isn't followed by `to(…)` or `linkedTo(…)` | Add the far end — `to()` for any entity |
| "*A connection is one edge…*" in **Code** | Steps such as `to*..3(` ask for routes | Find direct edges, or follow reach with a relationship (**Feeds** within *N* steps) or a *Path* |
| **0 connections**, and both ends have matches | No direct edge joins them the way the search asks | Try **Either way**, **Any link**, or drop the edge condition — the empty answer offers each. See [When nothing matches](/guide/finding-connections#when-nothing-matches) |

---

## Where to next

- [Finding Connections](/guide/finding-connections) — when you want the lines
  between things rather than the things: every connection from one set of
  entities to another.
- [Display Rules](/guide/display-rules) — when you want to colour the canvas by
  a rule you write.
- [Tracing Lineage on the Canvas](/guide/exploring-graph) — when you've found an
  entity and want to follow its lineage.
- [Import & Export](/guide/import-export) — when you're moving a library between
  Views, or Views between environments.
- [Search & Display Rules Reference](/docs/feature-search-and-rules-reference) — when
  you need the query language, every endpoint and scripting.
- [Native read-only queries: security](/docs/native-queries) — when you
  review or operate **Edit and run**.
