/**
 * The new Graph canvas's model of what is on the board.
 *
 * The board is a tree of drawn items: entities (a card, an open frame holding its children, or a
 * card listing its leaf children as rows), the rows themselves, a "+N more" tile per container
 * whose children are not all shown, skeleton cards while a container's first page loads, and an
 * alias where a container would draw a child another container draws.
 */

/** How containment is drawn: children inside their parent (Islands), below it on lines (Tree) — or
 *  not at all: every card in one lineage layering, its containers named on it (Flow). */
export type Arrangement = 'nested' | 'tree' | 'flow'
/** The arrangements that keep a reading direction, and cards placed by hand (Flow has neither). */
export type Containment = Exclude<Arrangement, 'flow'>

/** Which way the board reads: left to right, or top to bottom. */
export type FlowDirection = 'LR' | 'TB'

/** How an entity is drawn. */
export type EntityDisplay = 'card' | 'frame' | 'rows'

interface ItemBase {
  id: string
  /** The drawn container this item sits in; null at the top of the board. */
  parentId: string | null
  /** Containers between it and the top of the board. */
  depth: number
}

export interface VisibleEntity extends ItemBase {
  kind: 'entity'
  display: EntityDisplay
  expanded: boolean
  /** It holds others — by the server's count, by its type, or by children already loaded. */
  isContainer: boolean
  /** What it holds holds more in turn (not just leaves, as a table's columns): worth focusing
   *  inside. */
  deep: boolean
  /** The server's count of its children; null when unknown. */
  childCount: number | null
  /** Its children loaded so far. */
  loadedChildren: number
  /** A rows card's rows (leaf children), in order. */
  rows: readonly string[]
  /** Children not drawn (loaded past the window, or not loaded yet). Null when unknown but more
   *  exist. */
  hiddenChildren: number | null
  /** Its first page (or a next one) is loading. */
  loading: boolean
  /** Its last page failed to load. */
  failed: boolean
  /** Open, loaded, and nothing inside. */
  empty: boolean
  /** Open, and all it draws is one open container, with nothing else hidden: on the board the two
   *  are one island (its chrome is the inner one's tab). Islands only. */
  passThrough: boolean
  /** An island's pass-throughs, outermost first — the levels its tab names before its own. */
  chain: readonly string[]
  /** An open container's level of nesting on the board, from the top of the board (or the
   *  container focused inside): 1 and 2 draw as islands, 3 and deeper as sections. A pass-through
   *  takes its island's level. 0 for what is not open. */
  level: number
  /** Open, showing as many of its children as a window may, with more left out: Show more can
   *  add none — Focus inside shows them all. */
  capped: boolean
  /** Open, and the board had room for only this many of its window's children (fewer than the
   *  window: the board is full). Capped: Focus inside shows them all. Absent: room for its window. */
  cutTo?: number
  /** Loaded children a filter left out (the search's Show only and Hide), counted in
   *  `hiddenChildren`: Show more brings none of them. Absent: none. */
  filteredOut?: number
  /** Open, and its rows narrowed by a column filter (Filter columns): its footer counts what
   *  matches, and with none, a row says so. `complete`: every column is loaded, so what passes is
   *  every match; `partial`: columns remain on the server, found there only as far as it was asked.
   *  Absent: not narrowed. */
  narrowed?: 'complete' | 'partial'
  /** A container `DEPTH_MAX` levels below the focus (or deeper): drawn closed whatever was opened,
   *  as the board opens nothing there. Focus inside opens it. Absent: not that deep, or nothing to
   *  open. */
  tooDeep?: boolean
}

export interface VisibleRow extends ItemBase {
  kind: 'row'
  /** The rows card it is listed in. */
  parentId: string
  index: number
}

export interface VisibleMore extends ItemBase {
  kind: 'more'
  parentId: string | null
  /** The container whose children it stands for (null: the top of the board). */
  ownerId: string | null
  /** How many it stands for; null when unknown but more exist. */
  hidden: number | null
  /** Its container shows all a window may (`VisibleEntity.capped`); how many that is. */
  capped?: boolean
  shown?: number
  /** Of those it stands for, how many a filter left out: Show more brings none of them. */
  left?: number
  /** The board had no room for all its container's window (at the top of the board: for all it
   *  holds): the board is full. */
  full?: boolean
}

export interface VisibleSkeleton extends ItemBase {
  kind: 'skeleton'
  parentId: string
  index: number
}

/** A child another open container draws: each entity is drawn once, by the container that owns
 *  it, and every other open container that would draw it draws this in its place — a closed card
 *  that says where it is, a click away. Never a line's end, and it has no ports. */
export interface VisibleAlias extends ItemBase {
  kind: 'alias'
  /** The container that draws this tile; null only for a loop tile of the focus at the top of its
   *  own board (the focus holds itself). */
  parentId: string | null
  /** The entity it stands for. */
  of: string
  /** The container that draws that entity (null: the top of the board). */
  owner: string | null
  /** A loop tile: the entity is on the way here — the focus, or a container this one is inside —
   *  so it holds what this tile is in (a containment cycle). */
  loop?: true
}

export type VisibleItem = VisibleEntity | VisibleRow | VisibleMore | VisibleSkeleton | VisibleAlias

export interface VisibleTree {
  /** Items at the top of the board, in base order. */
  roots: readonly string[]
  items: ReadonlyMap<string, VisibleItem>
  /** Drawn container (frame, or a tree arrangement's open card) → its drawn children in base
   *  order: entities and aliases, then skeletons, then its more tile. Rows are not listed here. */
  children: ReadonlyMap<string, readonly string[]>
  /** Entities at the top of the board not drawn — a filter left them out, or the board had no room
   *  for them: the top's tile stands for them, and their lines end there. */
  leftOut?: ReadonlySet<string>
  /** Drawn with a budget (`drawMax`): the room left — reserved, not drawn — and what each drawn
   *  open container asked for and got. */
  budget?: DrawBudget
}

/** The board's drawing budget, as handed out. */
export interface DrawBudget {
  /** What is left to hand out: what Show more, Load more and Open level may take. */
  room: number
  /** Per drawn open container (not a rows card: rows cost nothing): its window (no more than it
   *  holds) and its tile, and what it got. */
  grants: ReadonlyMap<string, { want: number; got: number }>
}

/** How many levels below the focus the board opens: a container that deep is drawn closed
 *  (`VisibleEntity.tooDeep`), and Focus inside goes on from there. So whatever walks what is
 *  drawn — the model, the layouts, the lines — walks no deeper, and a frame's place in the board's
 *  stacking order (its depth) stays below every other layer. */
export const DEPTH_MAX = 64

/** Id of a container's "+N more" tile; `null` owner = the top of the board. */
/** The key the top of the board goes by where a container's id would (tiles, pins, kept children). */
export const TOP = '__top__'
export const moreTileId = (ownerId: string | null) => `more:${ownerId ?? TOP}`
/** Id of the chip at the board's edge for lineage with an entity outside the scope: on the left
 *  for what flows in from it, on the right for what flows out to it. */
export const stubTileId = (side: 'in' | 'out', entityId: string) => `stub:${side}:${entityId}`
/** Id of a loading container's i-th skeleton card. */
export const skeletonId = (ownerId: string, i: number) => `skeleton:${ownerId}:${i}`
/** Id of the card a container draws for a child another container draws. */
export const aliasId = (parentId: string, childId: string) => `alias:${parentId}:${childId}`
