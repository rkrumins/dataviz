# Import & Export

*For Builders and Administrators.*

Bring data in from a spreadsheet, take a full, re-importable backup out, or
move a View to another environment. This page tells you what each one needs,
then walks you through it. An import goes through the same **draft-and-review**
safety net as any other change, so a bad file can never silently corrupt your
graph.

> **Note:** *The one-sentence model* — Import stages changes on a draft for you
> to review before anything publishes; Export gives you a complete,
> re-importable copy of the graph whenever you need one.

---

## What needs version control

Some of this works on any data source; importing data needs
[version control](/guide/versioning-change-control), because an import always
lands in a draft.

| You want to… | Without version control | You also need |
| --- | --- | --- |
| [Export data](#exporting-data) | Works — you get a *cold copy* of the graph as it stands | The **Export graph data** switch (on by default) |
| [Export part of the canvas to edit](#exporting-part-of-the-canvas-to-edit) | Not available — a cold copy can't come back in | Version control on the data source, and the **Export graph data** switch |
| [Import data](#importing-data) | Not available | Version control on, for the deployment and the data source, and permission to manage the workspace's data sources |
| [Move a View](#moving-views-between-environments) as a View file | Works | The **View versions, import and export** preview, and **Export views** / **Import views** |
| [Move a View with its data](#importing-a-view-with-its-data) | Not available | Version control on the data source it comes from and the one it goes to, the same switches, and **Export graph data** |
| [Share display rules and saved searches](#view-libraries-rules-and-saved-searches) | Works | Permission to edit the View you import into |

All of these switches are in **Administration → Features**.

---

## Where to find it

Importing and exporting data happens on a **Context View**: open the **Import
/ Export** menu in its header (two arrows — the words show only on very wide
screens). It is the same menu in the Business and Technical views.

- **Export…** is there whenever **Export graph data** is on — on Published and
  in a draft, with or without version control.
- **Import…** is there whenever **Version control** is on for the deployment,
  but it works only in a draft. Outside one it's greyed out: *Available in Edit
  mode — start a draft to import.* See
  [Start editing](/guide/editing-in-a-draft#start-editing). On a data source
  without version control you can't start a draft, so
  [turn version control on](/guide/versioning-change-control#turn-on-version-control-for-a-data-source)
  first.
- Under **This view**, the same menu moves the View itself — **Export view…**,
  **Export view + data…** and **Update this view from a file…** — when your
  administrator has turned View files on. See
  [Moving views between environments](#moving-views-between-environments).

---

## Importing data

Import is built for bulk changes — onboarding a new system's worth of tables,
correcting a batch of metadata, or loading a one-off dataset — without hand-
editing dozens of nodes on the canvas.

1. Open a Context View on the data source and choose **Edit** to start or
   continue a draft.
2. Open **Import / Export** and choose **Import…**. The **Import data** dialog
   opens, with *How importing works* on the left.
3. **Download a starter template** — every column your data can carry, with an
   example row of each type (the Excel one explains each column on its Columns
   sheet; CSV and NDJSON are a click away) — or use your own file. To change
   what's already there, **export** it instead and edit that. Excel, CSV, TSV,
   NDJSON and JSON are all supported (older formats like `.xls` or Numbers files
   aren't — save as CSV first).
4. Edit the file anywhere — a spreadsheet, a script, whatever's convenient.
   Each property is its own column; add a `prop.<name>` column for a new one.
5. Back in the dialog, drop the file in (or click to browse). The **File
   format** is detected for you.
6. Under **How should it reconcile?**, choose **Add & update** or **Replace
   (authoritative)** — see [Choosing a reconcile mode](#choosing-a-reconcile-mode).
   Under **Match existing items by**, check how the file's rows find the items
   already there — see [Matching rows to existing items](#matching-rows-to-existing-items).
7. Choose **Import**. A CSV, TSV or NDJSON file can be up to 10 GB; a JSON or
   Excel file, which is read whole, up to 100 MB. The dialog shows how much of
   the file is up. If the upload stops (a dropped connection, a closed tab),
   choose the same file again and it picks up where it left off. The import
   then runs in the background, so you can keep working. When the server is
   busy with other imports and exports, yours waits its turn, and the dialog
   says how many are ahead of it. A multi-GB import takes a while: allow about
   an hour for every 5 million rows.
8. When it's done, you get a breakdown — how many items are new, updated,
   deleted, or need fixing — and a preview of the actual rows, with each
   relationship named by its two ends and its type. Nothing has
   touched Published. Choose **Review changes**: the **Changes & Reviews**
   panel opens on **Changes**, listing everything the import put in your draft.
   Up to 20,000 changes are laid out by container. A larger import is counted
   by type, then listed a page at a time: switch between **Entities** and
   **Relationships**, narrow by status or type, search by name, and expand any
   row to see its values before and after.
9. Publish the draft, or submit it for review, exactly as you would for any
   other change — see
   [Submit your draft for review](/guide/editing-in-a-draft#submit-your-draft-for-review).

**Import another** brings in a second file; each import adds to the same draft.
If an import fails, **Try again** takes you back to choose the file.

### The simple files

Besides the standard import file, **Import** takes the simpler files the
Playground starts from — handy when your data is a plain list of things and how
they connect:

* **things.csv** — `key`, `type`, `name`, and optionally `description` and `tags`
  (separated by `;`); any other column is a property;
* **connections.csv** — `from` and `to` (keys of things) and `type`;
* or one JSON file with `things` and `connections`.

Drop both CSV files at once, or the JSON file. Before anything is sent, the dialog
says what it found — how many things and connections — and names any type the
data source's semantic layer doesn't have; those rows would be refused. Types are
matched by the semantic layer's type names or ids, whatever their case. Each
thing's `key` becomes its URN (`urn:playground:<key>`, unless the key is already a
URN), so the next file with the same keys updates the same things.

Both kinds of file become the same rows on the server and are checked the same
way: one standard, two ways in. **Add more data** in the Playground opens this
dialog on a graph's Context View, in a draft.

New top-level entities that an import creates are placed in the View's layers,
so you see them on the canvas straight away. A View that lists its own entities
draws the first 200 of them; the draft bar's **+N new** chip says how many more
there are and opens **Changes**, which lists every one.

In a View that shows entities by type, **Add more data** places only what no
layer's rule already shows. **Replace** places everything it adds, because what
a View has placed is what its next Replace may delete and what its export takes.
So a Replace from the View doesn't remove what an earlier Add more added there,
and is refused while the View has nothing placed.

A View opens with 2,000 of what it places. The rest load from each column's
**Load more**, and each column's total counts them.

### Editing an export offline

To change what's already there, export it and edit the export: each of its rows
carries its item's id, so the import finds every one again. It can be imported
days later.

For example, a View holds three tables: `orders`, `customers` and
`orders_2019`. Export it as **Excel**, then:

1. On the **Nodes** sheet, change `orders`' `prop.owner` from `alice` to
   `dana`, and type `\N` in its `prop.tier` cell to remove that property. A
   cell you leave as it is, or empty, keeps its value.
2. Add a `prop.domain` column and fill it in for `orders` — or choose **Add new
   property columns** when you export.
3. Set `_op` to `delete` on the row of `orders_2019`, and delete the rows of its
   edges on the **Edges** sheet. To delete what a table contains too, set `_op`
   to `delete` on those rows as well.
4. Add a row for a new table, `refunds`: its `entityType` (`Table`), a `urn`
   that won't change (`urn:acme:table:sales.refunds`), its name and its owner.
   Leave `entity_id` empty.
5. On the **Edges** sheet, add its edge: `edgeType` `FLOWS_TO`, `sourceUrn`
   `urn:acme:table:sales.orders` and `targetUrn` `urn:acme:table:sales.refunds`.

Leave the greyed columns of the rows that were there as they are: `entity_id`,
`urn` and `baseVersion` are how the import finds each row's item, and what it
compares your edits with. Then import the workbook with **Match existing items
by** on **Entity ID**. The preview shows `orders` updated, `orders_2019`
deleted, and `refunds` and its edge new. Import the same workbook again and
nothing changes.

If someone changed the same items in the meantime, only the cells you changed
are applied, so their changes stay. If you both changed the same cell, that row
isn't imported: the preview names the field — *changed since you exported it:
description*. Export again and redo that edit; or, to keep yours, empty that
row's `baseVersion` and import the row again. Two rows for one item, or an edge
whose ends you changed, are refused the same way. To point an edge somewhere
else, delete its row (set `_op` to `delete`) and add a new one.

The same works back where the data came from. An Excel, JSON or NDJSON export
also lists the versions of each item that arrived with an import (in Excel, in
a hidden column), so a file exported in UAT, edited offline or not, merges in
dev, which sent them: see
[Working across environments](#working-across-environments). A CSV doesn't
carry them: it merges only in the environment it was exported from.

#### Dates and times

Dates and times are stored one way, however they were entered. A date is
stored as `2026-11-18`, and a date with a time in UTC as
`2026-11-18T05:42:00Z`.

- **Export:** dates and times go out in that form. In an **Excel** export
  their cells are formatted as text, so Excel keeps whatever you type into one
  exactly as you type it.
- **Import:** a date written another way is the same date:
  - another ISO form (`2026-11-18 07:42+02:00`);
  - a time with no zone, read as UTC;
  - an Excel date cell;
  - a date Excel rewrote in your computer's own format when you saved a CSV
    (`18/11/2026 05:42`).

  An unchanged date is not counted as an update. A date you changed is stored
  in the one form again.
- **Day first or month first:** a date such as `05/03/2026` can be read either
  way. When neither reading matches what is stored, its row is refused, with
  the code `ambiguous_date`. Write it as `2026-03-05` and import the row again.

A `urn` you give a new item is kept on it, and finds it again on the next
import. A new row needs one: a row with only an `entity_id` you made up for the
file is refused, because the next import couldn't find what it made and would
make it again. An edge to a new row that was refused is refused too, saying
which row (`end_refused`): fix that row, and the edge imports with it.

### Matching rows to existing items

Every item keeps one id for life, whatever matched it, so its history carries
on through every import. **Match existing items by** says how a row finds the
item it describes. Scripting it? [Export, edit offline, import back](/docs/import-export-api)
walks through each choice over the API, with every request and answer, and
[Send Data From Your Service](/docs/import-from-your-service) sends a service's
file from any language.

| Choice | A row finds its item by | Use it when |
| --- | --- | --- |
| **Entity ID** | its `entity_id`, else its `urn`, else a field its type matches imports by, else a unique qualified name | The file is an export of this data, edited (the default) |
| **URN** | its `urn` alone (or an `entity_id` of this graph) | Another system names its items by urn, as DataHub does |
| **A property** | its value of a property you name, such as `external_id` | Another system gives each item an id of its own, kept in a property |
| **A property**, with **Rows without it: find them by their urn** | its value of the property; a row without it, or whose value no item holds yet, by its `urn` | As above, but some rows have no such id (a top-level container), or the data was first loaded by urn |

**Entity ID — an export, edited.** The example above. Each exported row's
`entity_id` finds its item, and a new row is found by its `urn`.

**URN — a system that names its items by urn.** A catalog such as DataHub names
every table by a urn, and sends you its tables each night:

| kind | urn | entityType | displayName | prop.owner |
| --- | --- | --- | --- | --- |
| node | `urn:li:dataset:shop.orders` | Table | orders | alice |
| node | `urn:li:dataset:shop.customers` | Table | customers | dana |
| node | | Table | invoices | carol |

Its edges name their ends by urn too, in `sourceUrn` and `targetUrn`. Choose
**URN**. The first import makes each table and keeps its urn; every later one
finds it by the same urn and changes only what changed. The `invoices` row has
no urn, so it is refused — *it has no urn, and with identifier=urn a row is
found by its urn* — and a qualified name doesn't stand in for one. Give it its
urn. With **Add & update** the other rows import meanwhile; **Replace** deletes
nothing while a row is refused.

**A property — a system with ids of its own.** An ERP keeps an id of its own for
each table, and no urn:

| kind | prop.external_id | entityType | displayName | prop.owner |
| --- | --- | --- | --- | --- |
| node | E-1001 | Table | orders | alice |
| node | E-1002 | Table | customers | bob |

Its edges name their ends by the same id, in `source.external_id` and
`target.external_id`. Choose **A property** and type `external_id`. The first
import by it indexes the property, as the dialog says. After that, a file of
just `prop.external_id` and the column that changed — `E-1001` with a new
`prop.owner` — changes that column and nothing else, and a table someone added
in the app with its own `external_id` is found by it, not made twice.

**Rows without the property.** Some rows don't carry it. Here the ERP's file
starts with the domain that holds its tables, which has a urn but no
`external_id`:

| kind | urn | prop.external_id | entityType | displayName |
| --- | --- | --- | --- | --- |
| node | `urn:erp:sales` | | Domain | Sales |
| node | | E-1001 | Table | orders |

By **A property** alone, the `Sales` row is refused, and so is every edge to it.
Tick **Rows without it: find them by their urn**: `Sales` is then found by its
urn, and `orders` by its `external_id`. The same goes for items first loaded by
urn, or made in the app, which never had the property: a row whose value no item
holds yet is found by its urn too. An item found by its urn keeps its id and
takes the row's value, so the next import finds it by the property.

The choice marked **default** is the one in force for the data source: [Match
rows by](/guide/versioned-graph-settings#imports-identifier). A workspace admin sets it in the data source's
settings (**Open settings** on its **Versioning** tab, under **Imports**), or for
the whole workspace on its **Versioned graphs** tab. A fork can't match by a
property yet, so where its parent's default is a property, a fork's is
**Entity ID**, and the dialog says so. The property the data source identifies
its items by is the exception: it holds their urn, so a fork matches by it as
its parent does.

- **A row nothing matches** becomes a new item. Its id is made from the key that
  should have found it, so importing the file again finds it rather than making
  it twice.
- **A row with no key the choice reads** is refused, saying so: by **URN**, a
  row with no urn; by **A property**, a row with no value of it, even with a
  urn. Tick **Rows without it: find them by their urn** to find those by their
  urn instead.
- **Only the columns a row carries change.** A file of `external_id` and one
  changed column updates that column on those items and leaves everything else
  as it is. A row that changes nothing writes nothing.
- **Matching by a property for the first time** reads every item once, to index
  the property: minutes on a large graph. The dialog says when an import does
  this. Later imports only catch the index up, and find items people made or
  edited on the canvas since.
- **A value two items hold** refuses the rows that name it, naming both items.
  Values compare as text, with spaces at either end ignored; `ABC` and `abc` are
  different values.

### Choosing a reconcile mode

| Mode | What it does | Use it when |
| --- | --- | --- |
| **Add & update** | Creates new items and updates the ones that match. Never deletes anything. | The safe default — you're adding or correcting data. |
| **Replace (authoritative)** | Treats the file as the *complete* picture of the View you're importing from: its entities missing from the file are deleted, with their edges. The rest of the data source is untouched. It never deletes what the file names. A replace that would delete most of what it covers and create most of it again (a file whose rows don't match the graph's items) is stopped before it deletes anything. | You're re-uploading a full, canonical export of the View and want it to match exactly. |

> **Warning:** Replace mode can delete data. {brand} always shows you the exact
> count before you publish, but double-check your file is complete before
> choosing it.

When the replace guard stops an import, nothing is deleted and the file's rows
wait on your draft, the items they made placed in the draft's copy of the View.
Most often the file names its items another way: try again with another **Match
existing items by**. If the file really replaces most of what's there, choose
**Replace anyway**: the file is imported again into the same draft, its
deletions included, for you to review before you publish. The
data source's settings (**Open settings** on its **Versioning** tab, under
**Imports**) show the limits the guard uses, and a workspace admin can change
them there.

**What a replace never deletes.** An item a row of the file names stays, even
when that row is refused, and so does every item an edge row names as an end. A
refused delete row keeps only the item it matched: it meant to delete what it names. An item
the replace does delete takes its edges with it, in the same change.

**Delete only items that have this property.** With **A property**, a replace
deletes anything the file leaves out, including items made in the app or by
another source, which never had the property. Tick **Delete only items that have
this property** to delete only the items that hold it. The others stay, with
their edges, except an edge to an item the replace deletes, which goes with that
item.

**When rows are refused,** a replace deletes nothing, and the file's other rows
wait on your draft. The dialog lists the refused rows grouped by reason, each
reason with what to do. Fix them and choose **Try again**, or choose **Import
the rest anyway**: the replace goes on without them, and its deletions are
staged on your draft. When the refused rows have a urn but not the property you
match by, the dialog also offers **Find them by their urn**: the file is
imported again into the same draft, with **Rows without it: find them by their
urn** ticked. In a graph of 1,000 items or more, such a replace stops sooner,
once its first rows find almost nothing, and offers the same button.

### Working beside other drafts

Several people, and several connectors, can change one data source at once,
each in a draft of their own. When one publishes, the others' drafts are behind
the published graph: **Pull latest** brings its changes into yours, merging them
field by field, and asks you to choose only where you both changed the same
field. A connector whose import publishes itself does the same on its own: it
pulls the latest and publishes. Its draft waits for a person on such a conflict,
on rows it refused (unless it was told to go on without them), when the
published graph kept moving through three pulls, or on any other reason the
publish was refused. An import that changed nothing has nothing to publish: it
says *unchanged*, and that is a success. What others published meanwhile is
kept, however large the import.

Because an import lands on a draft, nothing is final until you publish or it's
merged through review — you can inspect, adjust, or abandon it like any other
set of changes.

---

## Exporting data

Export gives you a complete, **re-importable** copy of the graph — a real
backup, not just a report. Anyone who can read the workspace's data can export
it.

1. On a Context View, open **Import / Export** and choose **Export…**. The
   **Export data** dialog opens.
2. If you're in a draft, choose **Which version**: **My working branch**
   (includes your draft changes) or **Published** (what everyone else sees).
3. Choose **What to export**: **This view** (only what the View contains) or
   **Whole data source** (every entity in the graph).
4. Choose a format: the same five formats Import accepts — **Excel** is the
   best choice if you plan to edit it afterwards. For a spreadsheet format you
   can also **Add new property columns** to fill in.
5. Choose **Export** with the format's name — for example **Export XLSX**.

Before anything downloads, {brand} checks what the export will hold. If it
would hold nothing — say, none of the entities a View places are in this data
source — it tells you why instead of downloading an empty file. Then the
server **prepares the file**, up to 50 GB: the dialog shows its place in the
queue, then how far it has got, and your browser downloads it once it's ready.
You can close the dialog meanwhile: open it again and it picks the export up
where it is. If the download breaks off, your browser can resume it from where
it stopped, and the file is kept on the server for a day. A few hundred
thousand entities take seconds to prepare; tens of gigabytes take hours.

An export can always be brought back in through Import later, so it doubles
as a safety net before a big change and as a way to work with your data
outside {brand}.

### Exporting part of the canvas to edit

To work on a few entities and everything inside them, select them on the
canvas (Cmd- or Ctrl-click each) and choose **Export…** on the selection bar,
or right-click one and choose **Export with children…**. The **Export data**
dialog opens on just them: the file holds what you selected, everything inside
it at every level, and the relationships among them, nothing else. It's offered
on data sources with version control, because only they can take the file back.
In a trace, select cards the same way: the selection bar comes back with
**Export…** alone, since a trace allows no edits but exporting only reads.

Edit the file, then switch to Edit mode and use **Import** to bring it back.
Each row finds its entity again by its `entity_id`, only the cells you changed
are applied, and a cell someone else changed since you exported is refused
with the reason, as for any import ([Editing an export offline](#editing-an-export-offline)).
Export from **My working branch** when you are in a draft, so the file starts
from what you see.

### Data sources without version control

Export works here too: it reads the data source's graph as it stands — every
entity and relationship — as a **cold copy**, which your browser downloads
while it is read. Its rows carry each entity's URN rather than {brand}'s own
identity columns, so importing the file into a data source with version
control (this one, once version control is on, or another) matches the
entities by URN. Changes made to the graph while the file downloads may or may
not be in it.

### Limits

| Limit | Why |
| --- | --- |
| **Excel**: 1,048,575 rows per sheet (Nodes and Edges) | Excel's own limit. A larger export offers CSV instead, before anything downloads. |
| **Import**: 10 GB per CSV, TSV or NDJSON file; 100 MB per JSON or Excel file | A JSON or Excel file is read whole. A larger file can be split and imported in parts, each adding to the same draft. |
| **Rows per import**: none by default; 200,000 in the Playground unless its administrator chose otherwise | The Playground is shared by everyone. A file with more rows stops before anything is published, and the dialog says the limit. |
| **Export**: 50 GB per file | Preparing one that size takes hours. |
| **Several exports at once** | Exports take turns on the server. One being prepared waits in the queue, and the dialog shows how many are ahead of it. A data source without version control runs two exports at a time on each server: another waits for up to 15 minutes, then fails; try again later. |

CSV and TSV exports start with a UTF-8 byte-order mark, so Excel reads names
with accents and other non-ASCII characters correctly. Import handles files
with or without one.

---

## Moving views between environments

A View built in one environment can be brought into another where the same data
source is onboarded — build it in dev, check it in UAT, promote it to
production — without rebuilding it by hand.

| File | Holds | Use it when |
| --- | --- | --- |
| **View file** (`.view.json`) | The View's design: layers, placements, rules, display rules, settings, name, and its version history | The data is already there — the usual case |
| **View with its data** (`.view-package.zip`) | The design, plus the entities and relationships it shows (or the whole data source) | The data isn't there yet, or the View and its data should go live together |

Neither carries sharing, favourites or who can see the View: those belong to the
environment it lands in.

### Exporting a View

1. **Export** from the View's header, **Export…** on its card in the Explorer, or
   select several in the Explorer (or on a workspace's **Views** tab) and choose
   **Export**. On a Context View, **Import / Export → This view** has the same
   actions.
2. **Choose the version**: the current design, or an earlier one. Unsaved
   changes are saved as a new version first, so the file always matches a
   version you can find again.
3. **Choose what goes in**: **View only**, or **View + data**. With data, choose
   whose data — just this View's entities, or the whole data source — and
   whether it's the published data or your draft. View + data needs version
   control on the data source.
4. **Download.** Every file carries a fingerprint of the design, so the
   environment that imports it can tell whether it was changed on the way.

### Importing a View

Choose **Import view** in the Explorer or on a workspace's **Views** tab, or
drop the file anywhere on the Explorer page.

1. **File.** See what's in it — the View, its version, where it came from, and
   whether it's exactly what was exported — and choose what should happen:
   - **Update** the View that's already here, if it came from this one before
     (recommended when it did),
   - **Create a new View**, or **import a separate copy**,
   - or **overwrite** another View you can edit.
2. **Target.** Pick the data source it goes into. {brand} suggests the one that
   holds the same graph, measured on a sample of the View's own entities
   ("49 of 50 found here"). A View that brings its data can instead go
   **Into a new data source** — see below.
3. **Match.** Every entity the View places is looked up there, and you get a
   match percentage. Anything not found is **kept, marked "not found"** — it
   comes back to life if the entity appears later — or you can drop it, or remap
   it to another entity: **Remap** searches the data source for it by name (or
   takes a pasted URN). Types that don't exist there can be mapped to one that
   does, and you're told if the data source's ontology isn't the one the View
   was exported with. If everything matched, **Skip to review**.
4. **Adjust and review.** Rename it, change its description or anything else in
   the usual wizard steps, then import. The import is saved as a version, with
   where it came from and how well it matched.

When the View is already here, the import says how the two stand — the file is
newer, the View here has moved on, or both changed — and offers **Replace**
(take the file's design) or **Merge** (keep your changes here, the file wins
where both changed the same thing).

A file of several Views imports them together: choose where each source goes,
check them all at once, then review each one — create, update, copy, overwrite
another View, or skip. A type that's missing where the Views land is mapped once
for every View from that source.

> **Tip:** On a data source under version control, an import can **wait in a
> draft**: the new View, or the update, goes live when the draft is published or
> its review request merges, and stays private until then. It's the default where
> you can open drafts, and the draft's review in the
> [Review Center](/guide/review-center) shows the View beside any data changes.
> Choose **Submit for review** when the import finishes to send the draft
> straight to review; from a file of several Views, each waits in its own draft,
> and **Submit for review** sends them all, one review each.

### Subset views and views made from a query

A [subset view](/guide/managing-views#subset-views-a-searchs-matches-as-a-view)
travels as its search, and a
[view made from a query](/guide/managing-views#views-made-from-a-query) as its
query. **Match** checks the entities and types their searches name, and remaps
them as you choose, as it does for any View.

- **A subset view** names its base view as it was where it came from. Imported
  back into that workspace, it finds its base again. Anywhere else the base
  isn't there, so it lists no matches and says **Its base view isn’t
  available**: make it again from a view there. A subset of the whole data
  source has no base, and works wherever it lands.
- **An auto-updating view** travels without its members, which follow the data
  and aren't part of its design. It arrives waiting to update, and works them
  out against the data there the first time it's opened. Imported over a View
  that's already there, it keeps that View's members until then. What people
  chose travels with it: entities kept out or always included, and where they
  moved members. One made from a search names the view it searches in, as a
  subset names its base: where that view isn't there, it says **Can’t search**
  and works out no members.
- **A snapshot** travels with its members.

### Importing a View with its data

Drop a `.view-package.zip` in the same place. The journey is the same, with one
more step:

- **Data.** Before anything is written, the step says what the data will do in
  the data source you chose: how many entities and relationships it adds,
  updates, removes and leaves as they are, what it removes by name, and any row
  that won't apply. The data then goes into a **new draft** of that data source,
  so nothing is live yet. It adds and updates; it removes something only when
  you carry the removals made where the package came from (see below). You see
  how many entities are new, updated, removed or unchanged, and anything that
  couldn't be applied.
- **Match** then checks the View against that draft, so the entities the data just
  brought count as found, and the View goes into the **same draft**. Publish the
  draft, or send it for review, and the View and its data go live together.

Only a data source under version control can take the data: one here, or a new
one the package makes. On **Target**, choose **Into a new data source** and give
it a label, a connection and a graph name (checked as you type). Then pick its
semantic layer: {brand} picks the package's own or the best match, or choose
**Create from this package** or **No semantic layer**. **Data** then copies the
package into it as its first version, with no draft to publish, and every View
in the package is imported into it. You need permission to manage the
workspace's data sources. If you close the wizard meanwhile, the copy carries
on, and the data source's panel offers **Finish importing views**. Going back
to **Target**, or choosing the same file again, even in another browser, shows
the data source the package made: **Next** follows its copy, and **Make another
copy** makes a further one of your own, independent of it.

#### Promoting from dev to UAT to prod

A package keeps what you built: every entity and relationship keeps its id from
one environment to the next, with its urn, name and properties, and the View
keeps its own id, so importing it again updates it rather than making a copy.
To promote:

1. In dev, export the View with its data.
2. In UAT, import the package into the data source that already has the View.
   The **Data** step says what it will do there before you start.
3. If dev deleted something the View held, turn on **Also remove what was
   deleted in dev** to remove it in UAT too. The switch names the environment
   the package came from. The step lists what goes, and asks you to confirm when
   it is a lot.
4. Review the draft it makes, then publish it, or send it for review.
5. Export from UAT and import into prod the same way.

Importing the same package again changes only what changed.

**Edits made in the target are kept.** Someone may change an entity in UAT
after it was promoted. The next promotion then merges instead of overwriting:
dev's changes since the last promotion apply, and UAT's own changes stay, field
by field and property by property. If dev and UAT changed the same field
differently, the entity is listed under **Needs fixing**, naming the field, and
kept as UAT has it. Change it in UAT, or change it in dev and promote again.
It merges from the last version the two share: the one the target took with an
earlier package of the View, or one that arrived in dev from the target. If
they share none, the package's values are set as they are, and the **Data**
step says how many entities that applies to.

**Dev's changes arrive as one step.** A promotion is squashed, like
`git merge --squash`. However many times dev changed an entity, UAT gets one
step, from its own value to dev's latest, and the whole promotion is one
published revision. Dev's in-between values, and who made each one and when,
stay in dev's history.

**What dev deleted.** A package of one View carries what dev deleted of what
the View held when it was last exported as a package. **Also remove what was
deleted in dev** is off by default. Turned on, it removes those in the target, with what they
contain and their relationships, as in dev. It never removes:

- what dev only took out of the View but still has, which other Views may show;
- what exists only in the target, such as entities added in UAT;
- anything the target changed since it was promoted. That one is listed under
  **Needs fixing** and kept, for you to decide.

Every removal is a version, so a draft or a past revision can bring it back.

**The containers above a View's entities.** A package of one View carries the
containers its entities sit in, up to the top. The target creates any it is
missing, and leaves alone any it already has, with their own properties and
place. A target older than this version can't read those rows: it lists them
under **Needs fixing** and imports the rest.

**Where it came from.** The promotion's draft is named for what it brings, such
as *Promote: Finance lineage v7 from dev*, and its description says where the
data came from: the environment, the View and its version, the package file,
who exported it and when, and the removals it carries. The revision it
publishes keeps that: the data source's history, and each entity's own history,
show the draft each published revision came from, with its description. The
View's own version history
travels in the package, with each version's author and message.

Some things don't travel:

- **A whole data source's package** only adds and updates. Delete in the
  target what you deleted in the source.
- **References to other Views.** A View that reads another View's entities
  needs that View imported too.

To bring in just the View — for example where the data is already there —
choose **View only** on the File step. Into a data source here, a package of
several Views brings its data with one of them; import the others from the same
file with **View only**.

#### Working across environments

An import merges from the last version both sides share. Each exported row
carries the version its item had when it was exported. Excel, JSON, NDJSON and
View-package files also carry the versions that arrived with an import where
the file was made, and a View package carries what the View's earlier packages
sent. The environment importing it finds the newest it holds. The changes made
where the file came from apply, the changes made here stay, and a field both
changed is listed under **Needs fixing**, naming it. Nothing is lost when the
version found is older than it could be: at worst, a field shows under **Needs
fixing** that a newer one would have merged.

| How you work | What the import merges from |
| --- | --- |
| In one environment, editing exports offline | The version you exported. |
| Dev to UAT to prod, round after round, as View packages | The version the target took with the View's last package. |
| On UAT for weeks, then UAT to prod, as a View package | The version prod took with UAT's last package, however many times UAT changed the item since. |
| Starting over: bringing UAT's or prod's fixes back to dev, as anything but a CSV | The version that last arrived there from dev, however many times it changed since. |
| Items made separately in each environment, a CSV from elsewhere, or a data file promoted again | Nothing. The file's values are set, and the preview says how many items that applies to. |

Promote with View packages: they remember what they sent. A data file (Excel,
JSON or NDJSON) merges back where its data came from, but not when sent the same
way again.

To start a new round, first bring the fixes made in UAT and prod back to dev:
export the View with its data (or the data alone) there, and import it into dev
the same way. Dev then holds everything, and the next promotion carries only
what changes after it.

> **Note:** Moving Views between environments is a preview. If **Export** or
> **Import view** is missing, your administrator hasn't turned it on
> (**Administration → Features → View versions, import and export**), or has
> turned one direction off (**Export views** / **Import views**).

---

## View libraries: rules and saved searches

A View's [display rules](/guide/display-rules) and the
[searches saved for everyone](/guide/advanced-search#saving-and-sharing-searches)
on it make up its **library**, which travels on its own as a small file,
`<view name>.library.json` — from one View to another, in this environment or
the next. A View file carries the display rules but not the saved searches, so
this is how those move. Libraries don't need version control.

- **Export** it from the bottom of the Property Manager's **Display rules** tab,
  or with **Export library** at the bottom of Advanced Search's **Library**.
  Anyone who can open the View can.
- **Import** it the same way (**Import…** / **Import library…**) into a View you
  can edit. Choose **Add what's new**, **Add everything** or **Replace**, and
  check the item-by-item preview before anything changes.

There is no library for a whole data source: every View keeps its own. To give
every View of a data source the same rules and searches, someone who can edit
those Views can run the publish script in the
[Search & Display Rules Reference](/docs/feature-search-and-rules-reference#publish-a-pack-to-every-view-of-a-data-source).

---

## Where to next

- [Editing in a Draft](/guide/editing-in-a-draft) — when you want to check or adjust what an import put in your draft, then submit it.
- [The Review Center](/guide/review-center) — when an import is waiting for someone to review and merge it.
- [Versioning & Change Control](/guide/versioning-change-control) — when you need version control turned on, or want to undo a published import.
- [Building a Connector](/docs/connector-guide) — when a script or another system sends files on a schedule, from a few rows up to several gigabytes, and can publish them itself.
- [Display Rules](/guide/display-rules) — when you're moving display rules and saved searches in a library file.
