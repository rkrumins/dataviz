/**
 * The structure navigator: everything loaded, as a tree at the board's left — every top-level
 * entity, and below each open container all it has loaded, by name — and connected to the board:
 *  - a chevron opens and closes on the board (one open set: what the board opens is open here);
 *  - a click selects an entity and goes there (the board opens, widens or re-focuses until it is
 *    drawn, then brings it into view); ⌘/⇧-click adds it to the selection;
 *  - pointing at a row shows it on the board, and where the reader is on the board lights here;
 *  - a bar marks what is in view on the board; what lies behind a "+N more", or outside where the
 *    board is focused, says so;
 *  - a search keeps what matches and the containers above it — and, sharing the board's search
 *    box, lists below it what the whole graph holds that is not loaded ("Found elsewhere", with each
 *    one's path): a click goes there on the board, however deep.
 * One virtualised list and a WAI-ARIA tree: one tab stop; ↑ ↓ Home End move (on to what was found
 * elsewhere too), → opens (or steps in), ← closes (or steps out), ⇧→ opens the next level inside,
 * Enter selects and goes there, Space adds to the selection. The keys the list takes go no further;
 * the board's own keys go on to the board, on the row the keys are on — T, F, F2, C, Delete and
 * Backspace select it first, as on a card — and `/`, `?`, Esc and ⌘0–3 as anywhere on the board.
 */
import { createContext, memo, useContext, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { ChevronRight, EyeOff, Globe2, ListTree, Loader2, PanelLeftClose, RotateCw, Search, Shapes, X } from 'lucide-react'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/Tabs'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { ResizeHandle } from '@/components/canvas/search/panel/ResizeHandle'
import { useHostRect } from '@/components/canvas/search/studio/useHostRect'
import { resolveEntityName } from '@/lib/entityDisplayName'
import { cn } from '@/lib/utils'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'
import { useBoardActions } from '../boardContext'
import { useStepOf } from '../chrome/useStep'
import { useStableCallback } from '../useStableCallback'
import { actsOnSelection, selectForKey } from '../a11y/useBoardKeys'
import { pathClass, useBoardFocus, usePathLight } from '../state/boardFocus'
import { useInView } from '../state/boardView'
import { navigatorRows, SEARCH_MAX, type AliasRow, type EntityRow, type MoreRow, type NavigatorInput } from './navigatorRows'
import { TypesPanel } from './TypesPanel'
import type { AncestorRef } from '@/types/search'
import { formatPath } from '@/components/canvas/context-view/header/search/dropdownModel'

/** A server hit the board has not loaded: its name, type and path (outermost first). */
export interface FoundHit { urn: string; name: string; entityType: string; path: readonly AncestorRef[] }

/** The board's search, shared with the find box: its words, and what it found the board has not
 *  loaded. */
export interface NavigatorSearch {
  query: string
  /** The box searches names by their words (the board's default): the list matches as the search
   *  does (`NavigatorInput.words`). */
  words?: NavigatorInput['words']
  onQuery: (text: string) => void
  /** Hits not loaded, in the server's order. */
  found: readonly FoundHit[]
  /** How many the whole graph holds (null: not known yet). */
  total: number | null
  running: boolean
  /** Go to a hit on the board; warm its path up ahead of a click. */
  onGo: (hit: FoundHit) => void
  onWarm: (hit: FoundHit) => void
}

/** The list's rows past what is loaded: the "Found elsewhere" heading and its hits. */
type FoundRow = { kind: 'found-head'; id: string } | { kind: 'found'; id: string; hit: FoundHit; posInSet: number }

/** Its width: the narrowest and widest it may be, and the least the board keeps beside it. */
export const NAVIGATOR_MIN = 240
export const NAVIGATOR_MAX = 480
const BOARD_MIN = 840
const ROW_H = 32
const INDENT = 14
/** The levels the list indents. A row deeper stands where the next level would, and names its
 *  level: thirty levels down, the name still has the panel's width. */
const INDENT_LEVELS = 8
const indentOf = (depth: number) => 6 + Math.min(depth, INDENT_LEVELS) * INDENT
const NO_FOUND: readonly FoundHit[] = []

// What the panel memoises outlives a render, so none of it is a closure made in one: in V8 a
// render's closures share its scope, and each kept one would keep its render's input alive — and
// the callbacks kept in that render, and theirs (`useStableCallback`). Its derived functions are
// made here instead, holding only what they read.
const namesIn = (nodeIndex: NavigatorInput['nodeIndex'], persona: ReturnType<typeof usePersonaMode>) =>
  (id: string) => resolveEntityName(nodeIndex.get(id)?.data, persona, id)
const keysOf = (rows: ReadonlyArray<{ id: string }>) => (index: number) => rows[index]?.id ?? index
const hideOnUnmount = (focus: ReturnType<typeof useBoardFocus>) => () => focus.show(null)

/** The entities the list was built from. The list follows the board a beat behind, and the store
 *  may have moved on meanwhile (it empties while a draft's graph is read afresh): a row is named
 *  and coloured as it was when it was listed. */
const ListedNodes = createContext<ReadonlyMap<string, LineageNode>>(new Map())

export interface StructurePanelProps {
  width: number
  /** The width it was let go at. */
  onWidth: (width: number) => void
  onClose: () => void
  /** What the rows are made of (see `navigatorRows`). */
  input: Omit<NavigatorInput, 'nameOf' | 'query'>
  loading: ReadonlySet<string>
  failed: ReadonlySet<string>
  selectedIds: readonly string[]
  /** Load the next page of a container's children. */
  onLoadMore: (id: string) => void
  /** Open the next level inside a container (⇧→). */
  onOpenLevel: (id: string) => void
  /** The board's search (absent: the find box looks only at what is loaded). */
  search?: NavigatorSearch
}

export const StructurePanel = memo(function StructurePanel({
  width, onWidth, onClose, input, loading, failed, selectedIds, onLoadMore, onOpenLevel, search,
}: StructurePanelProps) {
  const persona = usePersonaMode()
  const actions = useBoardActions()
  const focus = useBoardFocus()
  // Closed under the pointer: the row it was on is no longer shown on the board.
  useEffect(() => hideOnUnmount(focus), [focus])
  // Structure (what is loaded, as a tree) or Types (every type in the graph, from the server).
  const [tab, setTab] = useState<'structure' | 'types'>('structure')
  const [ownQuery, setOwnQuery] = useState('')
  // Sharing the board's search, the box is its box: one query, on the board and here.
  const query = search ? search.query : ownQuery
  const setQuery = useStableCallback((text: string) => { if (search) search.onQuery(text); else setOwnQuery(text) })
  // The board answers first: the list follows a beat behind what it shows.
  const deferredInput = useDeferredValue(input)
  const deferredQuery = useDeferredValue(query)
  const words = search?.words
  const nav = useMemo(
    () => navigatorRows({ ...deferredInput, nameOf: namesIn(deferredInput.nodeIndex, persona), query: deferredQuery, words }),
    [deferredInput, persona, deferredQuery, words])
  const rows = nav.rows
  // Past what is loaded: what the whole graph holds that matches.
  const found = search && deferredQuery.trim() ? search.found : NO_FOUND
  const listRows = useMemo<Array<EntityRow | MoreRow | AliasRow | FoundRow>>(() => (found.length === 0 ? rows : [
    ...rows,
    { kind: 'found-head', id: '__found__' },
    ...found.map((hit, i): FoundRow => ({ kind: 'found', id: `found:${hit.urn}`, hit, posInSet: i + 1 })),
  ]), [rows, found])
  // The tree's items, which the keys walk: the entities, the rows standing for one listed
  // elsewhere, and what was found elsewhere in the graph.
  const itemIds = useMemo(() => listRows.flatMap((r) => (r.kind === 'more' || r.kind === 'found-head' ? [] : [r.id])), [listRows])
  const rowAt = useMemo(() => new Map(listRows.map((r, i) => [r.id, i])), [listRows])
  const selected = useMemo(() => new Set(selectedIds), [selectedIds])

  // ── Width: dragged at its right edge, never crowding the board ──
  const asideRef = useRef<HTMLElement>(null)
  const [rowEl, setRowEl] = useState<Element | null>(null)
  useLayoutEffect(() => setRowEl(asideRef.current?.parentElement ?? null), [])
  const host = useHostRect(rowEl)
  const max = host && host.width > 0 ? Math.max(NAVIGATOR_MIN, Math.min(NAVIGATOR_MAX, host.width - BOARD_MIN)) : NAVIGATOR_MAX
  const [liveWidth, setLiveWidth] = useState<number | null>(null)
  const shownWidth = Math.max(NAVIGATOR_MIN, Math.min(max, liveWidth ?? width))

  // ── The list ──
  const scrollRef = useRef<HTMLDivElement>(null)
  const getItemKey = useMemo(() => keysOf(listRows), [listRows])
  // eslint-disable-next-line react-hooks/incompatible-library -- the virtualizer's functions are read at render, by design
  const virtualizer = useVirtualizer({
    count: listRows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_H,
    overscan: 10,
    paddingStart: 4,
    paddingEnd: 12,
    getItemKey,
  })

  // A selection made anywhere (the board, the trail, a search) is brought into view here — once,
  // when its row is first listed (not again on every change of the board: the list scrolled
  // itself to it each time, and measured all its rows to do it).
  const lastSelected = selectedIds.at(-1)
  const shownSelection = useRef<string | null>(null)
  useEffect(() => {
    if (!lastSelected || shownSelection.current === lastSelected) return
    const index = rowAt.get(lastSelected)
    if (index === undefined) return
    shownSelection.current = lastSelected
    virtualizer.scrollToIndex(index, { align: 'auto' })
  }, [lastSelected, rowAt, virtualizer])

  // ── Keys: the WAI-ARIA tree ──
  const [focusedId, setFocusedId] = useState<string | null>(null)
  const [keyNav, setKeyNav] = useState(false)
  const focusRow = useStableCallback((id: string | undefined) => {
    if (!id) return
    setFocusedId(id)
    setKeyNav(true)
    const index = rowAt.get(id)
    if (index === undefined) return
    virtualizer.scrollToIndex(index, { align: 'auto' })
    // What was found elsewhere: the keys landing on it warm its way up, as pointing at it does.
    const row = listRows[index]
    if (row?.kind === 'found') search?.onWarm(row.hit)
  })
  const go = useStableCallback((id: string, add: boolean) => {
    if (add) { useCanvasStore.getState().selectNode(id, true); return }
    const { selectedNodeIds, selectNode } = useCanvasStore.getState()
    if (selectedNodeIds.length !== 1 || selectedNodeIds[0] !== id) selectNode(id)
    actions.reveal(id)
  })
  /** Go to what was found elsewhere: the board loads it and goes there, and the keys follow it to
   *  its row here once it is listed. */
  const goFound = useStableCallback((hit: FoundHit) => {
    setFocusedId(hit.urn)
    search?.onGo(hit)
  })
  const onKeyDown = useStableCallback((e: React.KeyboardEvent<HTMLDivElement>) => {
    if (itemIds.length === 0) return
    const at = focusedId ? itemIds.indexOf(focusedId) : -1
    const last = itemIds.length - 1
    // A key the list takes is its own: nothing past it hears it — the board's keys listen on the
    // page, and its pan waits on Space.
    const take = () => { e.preventDefault(); e.stopPropagation() }
    switch (e.key) {
      case 'ArrowDown': take(); focusRow(itemIds[at < 0 ? 0 : Math.min(at + 1, last)]); return
      case 'ArrowUp': take(); focusRow(itemIds[at < 0 ? 0 : Math.max(at - 1, 0)]); return
      case 'Home': take(); focusRow(itemIds[0]); return
      case 'End': take(); focusRow(itemIds[last]); return
    }
    if (at < 0 || e.target !== e.currentTarget) return
    const item = listRows[rowAt.get(itemIds[at])!] as EntityRow | AliasRow | Extract<FoundRow, { kind: 'found' }>
    // The board's keys (T, F, F2, C, Delete, Backspace) go on to the board, on the entity the row
    // stands for: it is selected first, as the card the keys are on is.
    const plain = !e.ctrlKey && !e.metaKey && !e.altKey
    if (item.kind === 'found') {
      // Not loaded: Enter goes there. Nothing here is selected, so the board's keys that act on
      // the selection stop here — they would act on something else.
      switch (e.key) {
        case 'Enter': take(); goFound(item.hit); return
        case ' ': case 'ArrowRight': case 'ArrowLeft': take(); return
      }
      if (plain && actsOnSelection(e.key)) take()
      return
    }
    if (item.kind === 'alias') {
      // It holds nothing here: → does nothing, ← goes to its container, and Enter goes to the
      // entity — its own row here, and its card on the board.
      switch (e.key) {
        case 'ArrowRight': take(); return
        case 'ArrowLeft': take(); focusRow(item.ancestors.at(-1)); return
        case 'Enter': take(); focusRow(item.of); go(item.of, false); return
        case ' ': take(); go(item.of, true); return
      }
      if (plain) selectForKey(e.key, item.of)
      return
    }
    const row = item
    switch (e.key) {
      case 'ArrowRight':
        take()
        // Too deep to open here: → opens it where the board is focused inside it.
        if (e.shiftKey) { if (row.isContainer && !row.tooDeep) onOpenLevel(row.id) }
        else if (!row.open) {
          if (row.tooDeep) actions.focusInside(row.id)
          else if (row.isContainer && row.place !== 'scope') actions.toggle(row.id)
        }
        else {
          const next = itemIds[at + 1] === undefined ? undefined : listRows[rowAt.get(itemIds[at + 1])!]
          if ((next?.kind === 'entity' || next?.kind === 'alias') && next.ancestors.at(-1) === row.id) focusRow(next.id)
        }
        return
      case 'ArrowLeft':
        take()
        if (row.open && row.place !== 'scope') actions.toggle(row.id)
        else focusRow(row.ancestors.at(-1))
        return
      case 'Enter':
        take()
        go(row.id, false)
        return
      case ' ':
        take()
        go(row.id, true)
        return
    }
    if (plain) selectForKey(e.key, row.id)
  })

  const loaded = deferredInput.nodes.length
  return (
    <aside
      ref={asideRef}
      aria-label="Structure"
      data-panel="graph-navigator"
      className="gx-navigator relative h-full flex-shrink-0 flex flex-col border-r border-black/[0.06] dark:border-white/[0.07] bg-canvas-elevated/80 backdrop-blur-xl"
      style={{ width: shownWidth }}
    >
      <header className="flex items-center gap-2 h-11 pl-3.5 pr-2 flex-shrink-0">
        <ListTree className="w-4 h-4 text-accent-lineage" aria-hidden />
        <span className="text-[13px] font-semibold text-ink tracking-tight">Structure</span>
        <span className="text-[11px] tabular-nums text-ink-muted">{loaded.toLocaleString()} loaded</span>
        <span className="flex-1" />
        <button
          type="button"
          className="w-7 h-7 rounded-lg flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08] transition-colors"
          aria-label="Hide the structure"
          title="Hide the structure"
          onClick={onClose}
        >
          <PanelLeftClose className="w-4 h-4" />
        </button>
      </header>
      <Tabs value={tab} onValueChange={(v) => setTab(v as 'structure' | 'types')} className="flex-1 min-h-0 flex flex-col">
        <TabsList aria-label="Browse by" className="mx-3 mb-2">
          <TabsTrigger value="structure" icon={ListTree} className="h-7 text-[12px]">Structure</TabsTrigger>
          <TabsTrigger value="types" icon={Shapes} className="h-7 text-[12px]">Types</TabsTrigger>
        </TabsList>
      {/* Each tab's panel, which its tab names (the other is there, empty and hidden: only the shown
          one is laid out). Each begins with something to focus, so the panel itself is no tab stop. */}
      <TabsContent value="types" tabIndex={-1} className="flex-1 min-h-0 flex-col data-[state=active]:flex"><TypesPanel /></TabsContent>
      <TabsContent value="structure" tabIndex={-1} className="flex-1 min-h-0 flex-col data-[state=active]:flex">
      <div className="px-3 pb-2 flex-shrink-0">
        <label className="relative flex items-center">
          <Search className="absolute left-2.5 w-3.5 h-3.5 text-ink-muted pointer-events-none" aria-hidden />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Escape' && query) { e.stopPropagation(); setQuery('') } }}
            placeholder="Find in what’s loaded"
            aria-label="Find in what’s loaded"
            className="w-full h-8 pl-8 pr-7 rounded-lg text-[12.5px] bg-black/[0.035] dark:bg-white/[0.06] border border-transparent focus:border-accent-lineage/40 focus:bg-transparent outline-none text-ink placeholder:text-ink-muted transition-colors [&::-webkit-search-cancel-button]:hidden"
          />
          {query && (
            <button type="button" className="absolute right-1.5 w-5 h-5 rounded-md flex items-center justify-center text-ink-muted hover:text-ink" aria-label="Clear the search" onClick={() => setQuery('')}>
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </label>
        {deferredQuery.trim() && (
          <p className="mt-1.5 px-0.5 text-[11px] text-ink-muted" aria-live="polite">
            {nav.matches === 0 ? 'Nothing loaded matches'
              : `${nav.matches.toLocaleString()} loaded${nav.matches > SEARCH_MAX ? ` · the first ${SEARCH_MAX} shown` : ''}`}
            {search && (search.running ? ' · searching the graph…'
              : search.total != null ? ` · ${search.total.toLocaleString()} in the graph` : '')}
          </p>
        )}
      </div>
      <div
        ref={scrollRef}
        role="tree"
        aria-label="Everything loaded"
        aria-multiselectable
        aria-activedescendant={keyNav && focusedId && rowAt.has(focusedId) ? `gx-nav-${focusedId}` : undefined}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onFocus={(e) => {
          // Tabbed in (not clicked): the ring shows at once, on the row the keys left, else the
          // selection, else the first.
          if (e.target !== e.currentTarget || !isFocusVisible(e.currentTarget)) return
          focusRow(focusedId && rowAt.has(focusedId) ? focusedId : [...selected].find((id) => rowAt.has(id)) ?? itemIds[0])
        }}
        onBlur={() => setKeyNav(false)}
        onPointerDown={() => setKeyNav(false)}
        className="relative flex-1 min-h-0 overflow-auto custom-scrollbar outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent-lineage/30"
      >
        <ListedNodes.Provider value={deferredInput.nodeIndex}>
        <div className="relative" style={{ height: virtualizer.getTotalSize() }}>
          {virtualizer.getVirtualItems().map((item) => {
            const row = listRows[item.index]
            if (!row) return null
            return (
              <div key={item.key} className="absolute left-0 top-0 w-full" style={{ height: ROW_H, transform: `translateY(${item.start}px)` }}>
                {row.kind === 'found-head' ? (
                  <div role="none" className="h-full mx-3 flex items-end pb-1.5 gap-1.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-ink-muted border-t border-black/[0.06] dark:border-white/[0.07]">
                    <Globe2 className="w-3 h-3" aria-hidden /> Found elsewhere in the graph
                  </div>
                ) : row.kind === 'found' ? (
                  <NavFoundRow
                    row={row}
                    setSize={found.length}
                    focused={keyNav && focusedId === row.id}
                    query={deferredQuery}
                    onGo={goFound}
                    onWarm={search!.onWarm}
                  />
                ) : row.kind === 'alias' ? (
                  <NavAliasRow row={row} focused={keyNav && focusedId === row.id} onGo={go} onFocusRow={setFocusedId} />
                ) : row.kind === 'entity' ? (
                  <NavEntityRow
                    row={row}
                    selected={selected.has(row.id)}
                    focused={keyNav && focusedId === row.id}
                    loading={loading.has(row.id)}
                    query={deferredQuery}
                    onGo={go}
                    onFocusRow={setFocusedId}
                  />
                ) : (
                  <NavMoreRow row={row} loading={loading.has(row.parentId)} failed={failed.has(row.parentId)} onLoadMore={onLoadMore} />
                )}
              </div>
            )
          })}
        </div>
        </ListedNodes.Provider>
        {listRows.length === 0 && !deferredQuery.trim() && (
          <p className="px-4 py-6 text-[12px] text-ink-muted">Nothing loaded yet.</p>
        )}
      </div>
      </TabsContent>
      </Tabs>
      <ResizeHandle
        width={shownWidth}
        min={NAVIGATOR_MIN}
        max={max}
        edge="right"
        label="Resize the structure"
        onResize={setLiveWidth}
        onCommit={(w) => { setLiveWidth(null); onWidth(w) }}
      />
    </aside>
  )
})

/** Focus that came from the keys, not a click — where the browser can tell. */
function isFocusVisible(el: HTMLElement): boolean {
  try { return el.matches(':focus-visible') } catch { return true }
}

/** The rails beside a row: one per level above it, in that level's type colour, in that level's
 *  column — so the levels the list indents, and no more. */
function Rails({ ancestors }: { ancestors: readonly string[] }) {
  return (
    <>
      {ancestors.slice(0, INDENT_LEVELS).map((id, i) => <Rail key={id} id={id} left={10 + i * INDENT + 9} />)}
    </>
  )
}
function Rail({ id, left }: { id: string; left: number }) {
  const { color } = useStepOf(useContext(ListedNodes).get(id), id)
  return <span aria-hidden className="gx-nav-rail absolute top-0 bottom-0 w-px pointer-events-none" style={{ left, background: `color-mix(in srgb, ${color} 35%, transparent)` }} />
}

/** A row deeper than the list indents names its level (the tree item says it to a screen reader). */
function LevelChip({ depth }: { depth: number }) {
  if (depth < INDENT_LEVELS) return null
  return (
    <span aria-hidden title={`Level ${depth + 1}`} className="gx-nav-level flex-shrink-0 h-4 min-w-[26px] px-1 rounded text-center text-[9.5px] leading-4 font-semibold tabular-nums text-ink-muted bg-black/[0.05] dark:bg-white/[0.08]">
      L{depth + 1}
    </span>
  )
}

/** A name with what a search matched in it marked. */
function Marked({ name, query }: { name: string; query: string }) {
  const q = query.trim().toLowerCase()
  const at = q ? name.toLowerCase().indexOf(q) : -1
  if (at < 0) return <>{name}</>
  return <>{name.slice(0, at)}<mark className="bg-accent-lineage/20 text-inherit rounded-[3px] px-px">{name.slice(at, at + q.length)}</mark>{name.slice(at + q.length)}</>
}

const PLACE_NOTE: Partial<Record<EntityRow['place'], string>> = {
  hidden: 'On the board behind its container’s “+N more”',
  outside: 'Outside where the board is focused',
  scope: 'The board is focused inside it',
}

const NavEntityRow = memo(function NavEntityRow({ row, selected, focused, loading, query, onGo, onFocusRow }: {
  row: EntityRow
  selected: boolean
  focused: boolean
  loading: boolean
  query: string
  onGo: (id: string, add: boolean) => void
  onFocusRow: (id: string) => void
}) {
  const { name, icon, color } = useStepOf(useContext(ListedNodes).get(row.id), row.id)
  const actions = useBoardActions()
  const focus = useBoardFocus()
  const inView = useInView(row.id)
  const where = usePathLight(row.id)
  const muted = row.place === 'outside' || row.place === 'hidden'
  return (
    <div
      id={`gx-nav-${row.id}`}
      role="treeitem"
      aria-level={row.depth + 1}
      aria-posinset={row.posInSet}
      aria-setsize={row.setSize}
      aria-expanded={row.isContainer ? row.open : undefined}
      aria-selected={selected}
      data-row={row.id}
      data-place={row.place}
      data-in-view={inView || undefined}
      title={PLACE_NOTE[row.place] ? `${name} — ${PLACE_NOTE[row.place]}` : name}
      className={cn(
        'gx-nav-row group/nav relative h-full mx-1.5 rounded-lg flex items-center gap-1.5 pr-2 cursor-pointer select-none',
        'hover:bg-black/[0.04] dark:hover:bg-white/[0.06]',
        selected && 'bg-accent-lineage/[0.12] hover:bg-accent-lineage/[0.16]',
        focused && 'ring-2 ring-inset ring-accent-lineage/45',
        pathClass(where),
      )}
      style={{ paddingLeft: indentOf(row.depth) }}
      onPointerEnter={() => focus.show(row.id)}
      onPointerLeave={() => focus.show(null)}
      onClick={(e) => { onFocusRow(row.id); onGo(row.id, e.metaKey || e.ctrlKey || e.shiftKey) }}
      onDoubleClick={() => {
        if (row.tooDeep) actions.focusInside(row.id)
        else if (row.isContainer && row.place !== 'scope') actions.toggle(row.id)
      }}
    >
      <Rails ancestors={row.ancestors} />
      <LevelChip depth={row.depth} />
      {inView && <span aria-hidden className="gx-nav-inview absolute -left-1.5 top-[7px] bottom-[7px] w-[3px] rounded-full bg-accent-lineage/75" />}
      {row.isContainer ? (
        // The tree item opens and closes from the keys (its aria-expanded); this is the pointer's way.
        <button
          type="button"
          tabIndex={-1}
          aria-hidden
          className="gx-nav-chevron w-5 h-5 flex-shrink-0 rounded-md flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/[0.1] disabled:opacity-40 disabled:hover:bg-transparent"
          title={row.place === 'scope' ? 'The board is focused inside it' : row.tooDeep ? 'Focus inside to open' : row.open ? 'Close' : 'Open'}
          disabled={row.place === 'scope'}
          onClick={(e) => { e.stopPropagation(); if (row.tooDeep) actions.focusInside(row.id); else actions.toggle(row.id) }}
        >
          {loading && row.open
            ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
            : <ChevronRight className={cn('w-3.5 h-3.5 transition-transform duration-150', row.open && 'rotate-90')} />}
        </button>
      ) : <span className="w-5 flex-shrink-0" aria-hidden />}
      <span
        className="w-[18px] h-[18px] flex-shrink-0 rounded-[5px] flex items-center justify-center"
        style={{ background: `linear-gradient(140deg, ${color}36 0%, ${color}12 100%)`, boxShadow: `inset 0 0 0 1px ${color}26` }}
      >
        <DynamicIcon name={icon} className="w-3 h-3" style={{ color }} />
      </span>
      <span className={cn('gx-nav-name flex-1 min-w-0 truncate text-[12.5px]', muted ? 'text-ink-muted' : 'text-ink', (selected || row.match) && 'font-medium')}>
        <Marked name={name} query={row.match ? query : ''} />
      </span>
      {row.place === 'hidden' && <EyeOff className="w-3 h-3 flex-shrink-0 text-ink-muted/70" aria-hidden />}
      {row.count != null && row.count > 0 && (
        <span className="flex-shrink-0 min-w-[20px] h-[18px] px-1.5 rounded-full text-[10.5px] leading-[18px] text-center tabular-nums text-ink-muted bg-black/[0.04] dark:bg-white/[0.07]">
          {row.count.toLocaleString()}
        </span>
      )}
    </div>
  )
})

/** An entity listed again, a second container holding it: where its own row is (what it holds is
 *  listed there). Pointed at, it lights the entity on the board; a click goes to it. */
const NavAliasRow = memo(function NavAliasRow({ row, focused, onGo, onFocusRow }: {
  row: AliasRow
  focused: boolean
  onGo: (id: string, add: boolean) => void
  onFocusRow: (id: string) => void
}) {
  const listed = useContext(ListedNodes)
  const { name, icon, color } = useStepOf(listed.get(row.of), row.of)
  const owner = useStepOf(row.owner == null ? undefined : listed.get(row.owner), row.owner ?? '')
  const focus = useBoardFocus()
  const where = row.owner == null ? 'at the top level' : `under ${owner.name}`
  return (
    <div
      id={`gx-nav-${row.id}`}
      role="treeitem"
      aria-level={row.depth + 1}
      aria-posinset={row.posInSet}
      aria-setsize={row.setSize}
      aria-selected={false}
      aria-label={row.loop ? `${name} holds this, listed ${where}` : `${name}, listed ${where}`}
      data-row={row.id}
      data-alias-of={row.of}
      {...(row.loop ? { 'data-alias-loop': '' } : {})}
      title={row.loop
        ? `${name} holds this, and this is inside it: a containment loop. It is listed ${where}, with what it holds.`
        : `${name} is in here too. It is listed ${where}, with what it holds.`}
      className={cn(
        'gx-nav-row group/nav relative h-full mx-1.5 rounded-lg flex items-center gap-1.5 pr-2 cursor-pointer select-none',
        'hover:bg-black/[0.04] dark:hover:bg-white/[0.06]',
        focused && 'ring-2 ring-inset ring-accent-lineage/45',
      )}
      style={{ paddingLeft: indentOf(row.depth) }}
      onPointerEnter={() => focus.show(row.of)}
      onPointerLeave={() => focus.show(null)}
      onClick={(e) => { onFocusRow(row.of); onGo(row.of, e.metaKey || e.ctrlKey || e.shiftKey) }}
    >
      <Rails ancestors={row.ancestors} />
      <LevelChip depth={row.depth} />
      <span className="w-5 flex-shrink-0" aria-hidden />
      <span className="w-[18px] h-[18px] flex-shrink-0 rounded-[5px] flex items-center justify-center border border-dashed" style={{ borderColor: `${color}73` }}>
        <DynamicIcon name={icon} className="w-3 h-3" style={{ color }} />
      </span>
      <span className="gx-nav-name flex-1 min-w-0 truncate text-[12.5px] text-ink-muted">{name}</span>
      {/* Where its row is, before its name gives way: what this row is for. */}
      <span className="flex-shrink-0 max-w-[55%] min-w-0 flex items-center gap-0.5 text-[11px] text-ink-muted/80">
        <span className="truncate">{row.loop ? '↻ ' : ''}{row.owner == null ? 'top level' : `in ${owner.name}`}</span>
        <ChevronRight className="w-3 h-3 flex-shrink-0" aria-hidden />
      </span>
    </div>
  )
})

/** A hit the board has not loaded: its name, and where it sits; a click (or Enter) goes there. */
function NavFoundRow({ row, setSize, focused, query, onGo, onWarm }: {
  row: Extract<FoundRow, { kind: 'found' }>
  setSize: number
  focused: boolean
  query: string
  onGo: (hit: FoundHit) => void
  onWarm: (hit: FoundHit) => void
}) {
  const { hit } = row
  // Not loaded: its look is its type's, as the server named it.
  const type = useViewEntityType(hit.entityType)
  const icon = type?.visual?.icon ?? generateIconFallback(hit.entityType)
  const color = type?.visual?.color ?? generateColorFromType(hit.entityType)
  // Its top-level entity and the two levels nearest it: what tells one hit from the next.
  const { crumbs, full: where } = formatPath([...hit.path])
  const shortWhere = crumbs.map((c) => ('ellipsis' in c ? '…' : c.ancestor.displayName || c.ancestor.urn)).join(' › ')
  return (
    <div
      id={`gx-nav-${row.id}`}
      role="treeitem"
      aria-level={1}
      aria-posinset={row.posInSet}
      aria-setsize={setSize}
      aria-selected={false}
      aria-label={`${hit.name}, found elsewhere in the graph${where ? `, in ${where}` : ''}`}
      data-found={hit.urn}
      title={where ? `${hit.name} — in ${where}` : hit.name}
      className={cn(
        'gx-nav-found relative h-full mx-1.5 px-2 rounded-lg flex items-center gap-1.5 cursor-pointer select-none hover:bg-black/[0.04] dark:hover:bg-white/[0.06]',
        focused && 'ring-2 ring-inset ring-accent-lineage/45',
      )}
      onPointerEnter={() => onWarm(hit)}
      onClick={() => onGo(hit)}
    >
      <span
        className="w-[18px] h-[18px] flex-shrink-0 rounded-[5px] flex items-center justify-center"
        style={{ background: `linear-gradient(140deg, ${color}36 0%, ${color}12 100%)`, boxShadow: `inset 0 0 0 1px ${color}26` }}
      >
        <DynamicIcon name={icon} className="w-3 h-3" style={{ color }} />
      </span>
      <span className="flex-shrink min-w-[40%] truncate text-[12.5px] font-medium text-ink"><Marked name={hit.name} query={query} /></span>
      {shortWhere && <span className="flex-1 min-w-0 truncate text-[11px] text-ink-muted" dir="rtl"><bdi>{shortWhere}</bdi></span>}
    </div>
  )
}

function NavMoreRow({ row, loading, failed, onLoadMore }: { row: MoreRow; loading: boolean; failed: boolean; onLoadMore: (id: string) => void }) {
  return (
    <div role="none" className="relative h-full mx-1.5 flex items-center" style={{ paddingLeft: indentOf(row.depth) + 20 }}>
      <Rails ancestors={row.ancestors} />
      {loading ? (
        <span className="flex items-center gap-1.5 text-[11.5px] text-ink-muted"><Loader2 className="w-3 h-3 animate-spin" /> Loading…</span>
      ) : failed ? (
        <button type="button" className="inline-flex items-center gap-1 text-[11.5px] text-accent-lineage hover:underline" onClick={() => onLoadMore(row.parentId)}>
          <RotateCw className="w-3 h-3" /> Couldn’t load · Retry
        </button>
      ) : (
        <button type="button" className="inline-flex items-center gap-1 h-6 px-2 -ml-2 rounded-md text-[11.5px] font-medium text-accent-lineage hover:bg-accent-lineage/10" onClick={() => onLoadMore(row.parentId)}>
          {row.remaining == null ? 'Load more' : `Load ${row.remaining.toLocaleString()} more`}
        </button>
      )}
    </div>
  )
}
