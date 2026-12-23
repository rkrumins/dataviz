# The New Graph Canvas (Preview)

*For Viewers and Builders who read Graph views.* The new Graph canvas opens a
Graph view on its top-level entities. Each one opens in place, its children
drawn inside it, level by level, as deep as the data goes. This page shows you
how to move through it, find anything in it, follow its lineage, trace from it,
arrange it and keep that arrangement, and change the data on it in a draft.

> **Before you start:**
> - The canvas is a preview. An administrator turns on **The new Graph
>   canvas** in **Administration → Features** (see
>   [Feature Switches](/guide/feature-switches)). It reaches open tabs within
>   about a minute and a half.
> - It opens **Graph** views only. Context Views and Hierarchy views open as
>   before.
> - With the switch off, Graph views open on the current Graph canvas, which
>   [Tracing Lineage on the Canvas](/guide/exploring-graph#trace-on-a-graph-or-hierarchy-view)
>   describes.

```mermaid
flowchart LR
  A["Open a Graph view"] --> B["The top level"]
  B --> C["Open a card in place"]
  C --> D["Focus inside a big one"]
  B --> E["Search, or go to any entity"]
  C --> F["Trace it, or open the Lens"]
  C --> G["Arrange the board and keep it"]
```

## The first screen

The board opens on the view's top-level entities, the ones nothing contains,
as cards. The first 200 are drawn, and a **Load more** tile at the end brings
the next 200. Lines between cards are their lineage, rolled up from everything
inside them.

![A Graph view on the new canvas: the structure panel on the left, Islands, Flow and Tree in the toolbar, and the view's top-level cards with the lineage between them](/docs-assets/guide/graph-board-first-screen.png)

| Where | What's there |
|---|---|
| The toolbar, left | **Structure** (shows or hides the structure panel), the path back out of a focused container, **Islands \| Flow \| Tree**, **Open level**, **Close all** and **Arrange** |
| The header | **Search this view…**, **Trace Lineage**, **Focus Lens**, **Display**, and, where you may edit, **Edit** or **Review & Save** |
| The left side | The structure panel, with **Structure** and **Types** tabs |
| Bottom left | The zoom (click the percentage for 100%), **Fit the board**, **Keyboard shortcuts** and the **Legend** |
| Bottom right | **Map of the board** |

Each card shows its type's icon, its name and its type. On the right, a pill
with a count, such as **8 ▸**, says how many entities it holds. Pointing at a
card shows its tools: **Details** and **Trace**, and on an entity that holds
others, **Focus inside** and **Search inside**. Small knobs on a card's sides
carry its lineage: flows in on the left, flows out on the right.

Zooming changes only how much each card says, never what is open or where it
sits. Zoomed out to 20% or less, the board shows an overview: one block for each
top-level island (one for each level in Tree, each column in Flow), with what it
holds and how many lines cross it. Click a block to zoom to it.

## Open what's inside

1. Click a card's count pill, double-click the card, or select it and press
   `→`. The card opens in place and its children appear inside it. Everything
   else moves aside; the card you clicked stays where it is.
2. A container shows its first 12 entities and a table its first 12 columns.
   The tile after them, such as **+24 more systems · Show more**, adds the
   next 24 (25 columns), up to 200 entities (100 columns).
3. To see all of a big container, choose **Focus inside** from its tools or its
   menu. The board then shows only that container. The path in the toolbar
   takes you back: **Back out to the whole graph**, or back out to any level
   in between.
4. To close a card, click its pill again, double-click it, or press `←`.
   **Close all** goes back to the top level; what was loaded stays loaded.

![Snowflake open as an island, SILVER and REPORTING closed inside it and GOLD open with its eight datasets and the lineage between them, and the structure panel open along the same path](/docs-assets/guide/graph-board-open.png)

**Open level** opens everything drawn one level deeper, nearest the middle of
the screen first. A run that loads a lot pauses every 2,000 entities and asks:
**Load 2,000 more**, **Load everything** or **Stop here**. Right-click a card
for **Open the next level inside** or **Open every level inside**.

What the tiles say:

| The tile or card says | What it means | What to do |
|---|---|---|
| **+24 more systems**, then **Show more** | There are more inside than are drawn. | Select it to draw the next ones. |
| **Showing 200 of 1,240**, then **Focus inside to see them all** | The container draws at most 200. | Select it to focus inside. |
| **The board is full · Focus inside** | The board draws up to 4,000 cards, and this container got only what fit. | Focus inside it, or close something. |
| **The board is full · Search to find one** | The same, at the top level. | Search for what you want. |
| **Shown in Billing** (or **Shown at the top level**) | This entity sits in two open containers. It's drawn once, in the other one. | Select the tile to go to it. |
| **↻ Holds this** | The data loops: this entity contains the one you opened, which contains it. | Select the tile to go to it. |
| **Nothing inside** | The container holds nothing. | — |
| **Couldn’t load ·** with a retry arrow | Its entities didn't arrive. | Select the arrow to try again. |

## Islands, Flow and Tree

**Islands | Flow | Tree** in the toolbar changes how the board is laid out.
What's open stays open, and the cards glide to their new places.

| Layout | How it draws containment | Good for |
|---|---|---|
| **Islands** (the default) | An open container is a tinted island with its children inside; from the third level down, a titled section. A container with only one open container inside shares that one's island, its name in the island's title. | Reading what holds what, with lineage between |
| **Flow** | Open containers give way to what they hold. Each card says where it sits (**Finance › Billing**), and lineage reads left to right, from sources to consumers. | Following data from where it starts to where it ends |
| **Tree** | An organisation chart: each open card's children in a row beneath it, one level to a lane. A long row folds into a stack (**+18 more**, then **systems · show them**), whose list shows or opens any of them. | Seeing the shape of the hierarchy |

![The same open levels in Flow: columns from Sources to Consumers, the domains on the left, then SILVER, GOLD's datasets in two stages and REPORTING, and Tableau on the right](/docs-assets/guide/graph-board-flow.png)

![The same open levels in Tree: one lane for each level, Snowflake over SILVER, GOLD and REPORTING, GOLD over its datasets, and stacks such as +5 more holding the rest](/docs-assets/guide/graph-board-tree.png)

## Find your way: the structure panel

The structure panel lists everything loaded as a tree. Select a row to select
that entity on the board and go to it; its chevron opens or closes it on the
board. Rows show where each entity is: on the board, behind a container's
**+N more**, or outside where the board is focused.

- **Find in what’s loaded** searches the panel. Below what's loaded, **Found
  elsewhere in the graph** lists matches the board hasn't loaded yet; select
  one to go to it.
- The **Types** tab lists every entity type in the graph with how many there
  are. Select a type to page through its entities, or search them with
  **Find in …**, and select one to go to it on the board.

Pointing at a row lights the entity's island, its path in the tree, or its
cards in Flow. Select a card on the board and a trail of its containers shows
at the top of the board.

## Search, and go to any entity

1. Press `/`, or click **Search this view…**, and type part of a name. On this
   canvas the box finds names by their words: each word you type starts a word
   of the name, so `cust ord` finds `customer_orders`. To look in descriptions,
   tags and properties too, set **Look in** to **Everything**; it then finds
   what you type anywhere in them.
2. Select a match. The board opens every container above it, however deep,
   draws it, and centres on it.
3. Matches are marked on the board. A closed card shows how many it holds (✦),
   and a **+N more** tile shows how many are behind it: select that count to
   draw them.

To search one container, choose **Search inside** from its tools or its menu,
or **Find in these** on a **+N more** tile. `⌘⇧F` (`Ctrl-Shift-F`) opens all
the results in a panel beside the board. More in
[Advanced Search](/guide/advanced-search).

## Lineage and other relationships

- **Lines** join cards that feed each other. Pointing at a card lights its
  lines: upstream in one colour, downstream in another.
- **A dashed line is rolled up** from what two cards hold: open either card and
  the line moves to the entities inside that carry it.
- **Other relationships** in the view (owners, uses, references and so on) are
  dotted lines in their type's colour.
- **Legend**, bottom left, lists each kind of line on the board. Its eye hides
  or shows that kind, **Only** shows that kind alone, and **Show all** brings
  every kind back. Its button says how many are hidden.
- **Display → Edge density** sets when lines are drawn: **On hover**, **On
  click**, **Adaptive** (the default) or **All edges**. The **Display** menu
  also sets card density, icons, line weight and colours, and the map, with
  **Reset** to put them back.

Display rules colour, frame and tag cards and lines here as on a Context View.
See [Display Rules](/guide/display-rules).

## Trace and the Lens

To trace, select a card and press `T`, Shift-double-click a card, or choose
**Trace** from its tools or **Trace Lineage** in the header. The board draws
the trace in Flow, in columns by hop: the entity in the middle (**Focus**),
upstream to the left (**1 up**, **2 up**), downstream to the right
(**1 down**). The trace's dock works as on a Context View: depth, sides,
**Copy link**, **Keep**, **Export** and earlier traces (see
[Tracing Lineage on the Canvas](/guide/exploring-graph#read-a-trace)).

Press `Esc`, select **Exit Trace** in the header, or close the dock with
its ×, to leave. The board comes back exactly as it was. Nothing can be
edited while a trace is drawn.

![A trace from fact_revenue: four SILVER datasets one hop up on the left, fact_revenue and its columns in the middle as the focus, rpt_executive_kpis one hop down on the right, and the trace dock below](/docs-assets/guide/graph-board-trace.png)

Press `F` with one entity selected, or choose **Focus Lens**, to open the
[Lineage Lens](/guide/lineage-lens). In the Lens, **Show on canvas** opens the
path on the board and frames it.

## Arrange the board, and keep it

- **Drag a card** to move it where you want it (in Islands). It stays there
  until you choose **Arrange → Tidy up**, which puts moved cards back in line.
- **Your board is kept for you**: what's open, where you moved cards, the
  layout and where you were. It's kept in this browser, for your last 40 views.
- **Arrange → Save as the view’s default** (editors of the view) makes this
  arrangement the one everyone sees until they arrange the view themselves.
  **Back to the view’s default** forgets yours, and **Clear the view’s
  default** removes the view's.

## Edit in a draft

In a draft you may edit, the board takes the same edits as a Context View,
staged as you go and saved with **Review & Save**
([Editing in a Draft](/guide/editing-in-a-draft)):

| To | Do this |
|---|---|
| Rename | Select the card and press `F2`, or **Rename** in its menu. |
| Add an entity | `N`, **Create Entity Here** on the board's right-click menu, or **Add Child Entity** on a card's. |
| Move an entity to another parent | Drag the card's grip onto another card, or onto empty board for the top level. A chip says what the drop does, such as **Move inside Billing · changes the data**. Or choose **Move to another parent…**. |
| Link two entities | Drag from a card's link handle to another card, or choose **Link to…**. |
| Duplicate or delete | `⌘D` (`Ctrl-D`) or **Duplicate…**; `Delete` or **Delete from the data**. Each offers **Undo**. |
| Change several at once | Select them, then **Compare & edit** in the bar at the bottom. |

A plain drag only arranges the board. Only the grip changes the data.
Staged changes are marked on their cards: new, edited or deleted; a closed
card holding a change says so.

Changes already saved on the draft are counted on closed cards: beside its
pill, a closed card says how many sit inside it, at any depth, over a bar of
new, edited and removed. Click the count to step through them on the board, or,
where the draft holds too many to list, to open the card. **Display** ›
**Count changes inside cards** turns the counts off.

On a draft with a very large number of changes, **Review & Save** says how many
it holds and offers **Publish this draft…** at once, while its changes are
still being counted by type.

## Use the keyboard

Press `?` on the board, or the keyboard button beside the zoom, for every key.
The main ones:

| Key | What it does |
|---|---|
| `Tab` | To the board (the selected card, else the first), then that card's tools |
| `↑` `↓`, `Home` `End` | The card before or after, the first or the last |
| `→` / `←` | Open a card, or step inside it / close it, or step out |
| `Space` | Add the card to the selection, or take it out |
| Shift + `F10` | The card's menu (or the menu key) |
| `/` | Search this view |
| `⌘0` / `Ctrl-0` | Fit the board |
| `T`, `F` | Trace the selection; the Lens on the one selected |
| `Esc` | Close a menu, the drawer or the search, then let go of the selection |

## Big and deep graphs

- The board draws up to 4,000 cards. Past that, a container gets only its tile
  (**The board is full**): focus inside it, or close something. A **+N more**
  tile always says how many it stands for.
- A container more than 64 levels below where you are opens where you focus
  inside it: its pill says **Focus inside to open**.
- Entities are loaded as you open them. The structure panel's **Found
  elsewhere** and the search reach the whole graph, loaded or not.

## If the canvas runs into a problem

If something goes wrong on this canvas, it shows **The new Graph canvas ran
into a problem** in place of the board. Anything staged in your draft is kept.

- **Reload the canvas** starts it again.
- **Open on the current Graph canvas** opens this view on the current canvas,
  until you choose **Back to the new Graph canvas** or reload the page.
- **Details** shows the error, and **Copy details** copies it for whoever
  looks after {brandShort}.

More in [Troubleshooting](/guide/troubleshooting#on-a-views-canvas).

## What's not there yet

- Entities deleted in your draft and saved aren't drawn after you reload the
  page. The draft's list of changes still has them.
- A line's end can't be dragged to another entity. Delete the line and draw a
  new one.
- After you go to an entity, each container above it shows only the way down,
  with a **+N more** tile for the rest. The entity's lineage to what those
  tiles hold isn't drawn until you select **Show more** on them.
- There's no setting to turn off single-letter keys, and the board can't be
  panned from the keyboard: use **Fit the board** and the zoom keys.
- Containment declared from child to parent (such as **BELONGS_TO**) is read
  as parent to child, here as on the other canvases, so such a hierarchy is
  drawn upside down.

## Where to next

- [Tracing Lineage on the Canvas](/guide/exploring-graph) — the trace's dock,
  links and saved traces.
- [The Lineage Lens & Context View](/guide/lineage-lens) — one entity's
  connections, laid out.
- [Advanced Search](/guide/advanced-search) — every match in a view, with
  conditions.
- [Editing in a Draft](/guide/editing-in-a-draft) — from a staged change to a
  published one.
