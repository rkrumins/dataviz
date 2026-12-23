/**
 * Tree: the deck a row folds its other closed cards into — a small stack of cards with the first
 * few glyphs fanned on it and how many it holds. A click lists them: a row shows that card in
 * its place in the row (it stays), its chevron opens it; past what is loaded, load more — or, at a
 * window's cap or with the board full, focus inside, where every one of them is drawn (at the top
 * of a full board, a search finds one). From the keyboard the list (or its find box, once it has
 * one) holds the focus and names the row the keys are on: ↑ ↓ move, Enter shows that card, → or
 * Shift+Enter shows it and opens it.
 */
import { memo, useEffect, useId, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import * as Popover from '@radix-ui/react-popover'
import type { NodeProps } from '@xyflow/react'
import { ChevronRight, EyeOff, Focus, Layers, Plus, Search } from 'lucide-react'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { nodeIndexOf } from '@/lib/storeIndex'
import { cn } from '@/lib/utils'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { useBoardActions } from '../boardContext'
import { useStep } from '../chrome/useStep'
import { lightClass, useBoardFocus, useEntityLight } from '../state/boardFocus'
import { useHiddenMatches } from '../state/boardMatches'
import { sameBoardNode, type BoardNode, type DeckNodeData } from '../toFlow'
import { nameIdOf } from '../a11y/ids'
import { useCardTab } from '../state/boardCursor'

/** The glyphs fanned on a deck. */
const FAN = 3
/** A list longer than this offers a search. */
const SEARCH_AT = 8
const NO_FOLDED: readonly string[] = []
const NO_NODES: readonly LineageNode[] = []

/** What a deck holds, as a noun: its cards' type, plural ("systems") — else what its row's card
 *  holds. */
function useDeckNoun(data: DeckNodeData, count: number): string {
  const first = useCanvasStore((s) => (data.folded[0] ? nodeIndexOf(s.nodes).get(data.folded[0]) : undefined))
  const parent = useCanvasStore((s) => (data.parentId ? nodeIndexOf(s.nodes).get(data.parentId) : undefined))
  const parentType = useViewEntityType(String(parent?.data?.type ?? ''))
  const typeId = first ? String(first.data?.type ?? '') : parentType?.hierarchy?.canContain?.[0] ?? ''
  const type = useViewEntityType(typeId)
  if (!typeId) return count === 1 ? 'item' : 'items'
  return (count === 1 ? type?.name ?? typeId : type?.pluralName ?? `${type?.name ?? typeId}s`).toLowerCase()
}

function Glyph({ id, i }: { id: string; i: number }) {
  const { icon, color } = useStep(id)
  return (
    <span
      className="gx-deck__glyph w-6 h-6 rounded-[8px] flex items-center justify-center ring-2 ring-[var(--nx-bg-elevated)]"
      style={{ background: `linear-gradient(140deg, ${color}40 0%, ${color}18 100%)`, marginLeft: i === 0 ? 0 : -8, zIndex: FAN - i }}
    >
      <DynamicIcon name={icon} className="w-3 h-3" style={{ color }} />
    </span>
  )
}

function DeckRow({ id, optionId, active, onPick }: { id: string; optionId: string; active: boolean; onPick: (id: string, open: boolean) => void }) {
  const { name, icon, color } = useStep(id)
  const node = useCanvasStore((s) => nodeIndexOf(s.nodes).get(id))
  const count = typeof node?.data?.childCount === 'number' ? node.data.childCount : null
  const focus = useBoardFocus()
  return (
    <div
      id={optionId}
      role="option"
      aria-selected={active}
      aria-label={count != null && count > 0 ? `${name}, ${count.toLocaleString()} inside` : name}
      className={cn('group/deck flex items-center gap-2 h-9 px-2 rounded-lg cursor-pointer hover:bg-accent-lineage/[0.08]', active && 'bg-accent-lineage/[0.08]')}
      data-deck-row={id}
      onClick={() => onPick(id, false)}
      onPointerEnter={() => focus.show(id)}
      onPointerLeave={() => focus.show(null)}
    >
      <span className="w-6 h-6 rounded-[7px] flex items-center justify-center flex-shrink-0" style={{ background: `linear-gradient(140deg, ${color}38 0%, ${color}12 100%)` }}>
        <DynamicIcon name={icon} className="w-3.5 h-3.5" style={{ color }} />
      </span>
      <span className="flex-1 min-w-0 truncate text-[12.5px] text-ink">{name}</span>
      {count != null && count > 0 && (
        // The pointer's way to open it — the keys' is → (or Shift+Enter) on its row, and an option
        // holds no control of its own.
        <span
          aria-hidden
          className="flex items-center gap-0.5 h-6 pl-2 pr-1 rounded-full text-[11px] tabular-nums text-ink-muted bg-black/[0.04] dark:bg-white/[0.07] hover:text-ink hover:bg-accent-lineage/15"
          title={`Show and open ${name}`}
          onClick={(e) => { e.stopPropagation(); onPick(id, true) }}
        >
          {count.toLocaleString()} <ChevronRight className="w-3 h-3" />
        </span>
      )}
    </div>
  )
}

export const DeckTile = memo(function DeckTile({ id, data }: NodeProps<BoardNode>) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const focus = useBoardFocus()
  const light = useEntityLight(id)
  // Matches of the search standing folded into it (and behind its "+N more").
  const matches = useHiddenMatches(id)
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  // The row the keys are on (of those listed).
  const [active, setActive] = useState(0)
  const listId = useId()
  const hintId = useId()
  const headId = useId()
  // A card picked from the list takes focus, there in the row: the list doesn't give it back to the deck.
  const picked = useRef(false)
  const deck = data.kind === 'deck' ? data : null
  const folded = deck?.folded ?? NO_FOLDED
  const count = folded.length + (deck?.hidden ?? 0)
  // Children the search's Show only or Hide left out: beside the count, never listed or loaded.
  const left = deck?.left ?? 0
  const onlyLeft = left > 0 && count === 0 && deck?.hidden != null
  const noun = useDeckNoun(deck ?? { kind: 'deck', parentId: null, folded: [], hidden: 0, capped: false }, onlyLeft ? left : count)
  // At the top no card above the row names what was left out: said as Islands' top tile says it.
  const leftNoun = deck?.parentId == null ? null : noun
  // The store's names only while the list is open (it finds by them): closed, a deck renders on
  // no landing.
  const names = useCanvasStore((s) => (open ? s.nodes : NO_NODES))
  const listed = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return folded
    const index = nodeIndexOf(names)
    return folded.filter((f) => String(index.get(f)?.data?.label ?? f).toLowerCase().includes(q))
  }, [folded, query, names])
  const at = Math.max(0, Math.min(active, listed.length - 1))
  const optionId = (i: number) => `${listId}-${i}`
  // The row the keys landed on, in sight in the list.
  useEffect(() => {
    if (open) document.getElementById(`${listId}-${at}`)?.scrollIntoView?.({ block: 'nearest' })
  }, [open, at, listId])
  if (!deck) return null
  const unknown = deck.hidden == null
  const searchable = folded.length > SEARCH_AT
  const pick = (target: string, openIt: boolean) => {
    picked.current = true
    setOpen(false)
    focus.show(null)
    actions.unfold(target, openIt)
  }
  // The list's keys, from the list or from its find box (which keeps the caret's keys: ← →, Home,
  // End, and → but at the end of what is typed).
  const onListKey = (e: KeyboardEvent<HTMLElement>) => {
    if (listed.length === 0) return
    const typing = e.currentTarget instanceof HTMLInputElement
    const move = (to: number) => {
      e.preventDefault()
      setActive(to)
      focus.show(listed[to])
    }
    switch (e.key) {
      case 'ArrowDown': move(Math.min(at + 1, listed.length - 1)); return
      case 'ArrowUp': move(Math.max(at - 1, 0)); return
      case 'Home': if (!typing) move(0); return
      case 'End': if (!typing) move(listed.length - 1); return
      case 'Enter': e.preventDefault(); pick(listed[at], e.shiftKey); return
      case ' ': if (!typing) { e.preventDefault(); pick(listed[at], false) } return
      case 'ArrowRight': {
        const input = typing ? (e.currentTarget as HTMLInputElement) : null
        if (input && input.selectionStart !== input.value.length) return
        e.preventDefault()
        pick(listed[at], true)
      }
    }
  }
  return (
    <Popover.Root open={open} onOpenChange={(o) => { setOpen(o); setActive(0); if (!o) { setQuery(''); focus.show(null) } }}>
      <Popover.Trigger asChild>
        <button
          id={nameIdOf(id)}
          type="button" tabIndex={tab}
          className={cn('gx-deck nodrag nopan relative h-full w-full rounded-[14px] border flex items-center gap-3 px-3 text-left', matches > 0 && 'gx-has-match', lightClass(light))}
          data-tile-id={id}
          data-full={deck.full || undefined}
          data-matches={matches || undefined}
          disabled={onlyLeft}
          aria-label={onlyLeft ? `${left.toLocaleString()} ${leftNoun ? `${leftNoun} ` : ''}left out by the search`
            : `${count.toLocaleString()}${unknown ? '+' : ''} more ${noun}${matches > 0 ? `, ${matches.toLocaleString()} matching` : ''}${left > 0 ? `, ${left.toLocaleString()} left out` : ''} — list them`}
        >
          {matches > 0 && (
            <span className="gx-match-corner inline-flex items-center h-5 px-2 rounded-full text-[10.5px] font-semibold whitespace-nowrap bg-amber-500 text-white" aria-hidden>
              ✦ {matches.toLocaleString()}
            </span>
          )}
          <span className="flex items-center flex-shrink-0">
            {folded.slice(0, FAN).map((f, i) => <Glyph key={f} id={f} i={i} />)}
            {folded.length === 0 && (
              <span className="w-6 h-6 rounded-[8px] flex items-center justify-center bg-accent-lineage/10 text-accent-lineage">
                {onlyLeft ? <EyeOff className="w-3.5 h-3.5" /> : <Layers className="w-3.5 h-3.5" />}
              </span>
            )}
          </span>
          <span className="min-w-0 flex-1">
            <span className="gx-tile-label block truncate text-[13px] font-semibold text-ink">
              {onlyLeft ? `${left.toLocaleString()} left out` : `+${count.toLocaleString()}${unknown ? '+' : ''} more`}
            </span>
            <span className="gx-detail block truncate text-[11px] text-ink-muted">
              {onlyLeft ? (leftNoun ? `${leftNoun} · left out by the search` : 'Left out by the search')
                : `${noun} · ${deck.full ? 'the board is full' : 'show them'}${left > 0 ? ` · ${left.toLocaleString()} left out` : ''}`}
            </span>
          </span>
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          side="bottom"
          align="center"
          sideOffset={10}
          collisionPadding={16}
          className="z-50 w-[300px] max-h-[min(380px,var(--radix-popover-content-available-height))] flex flex-col rounded-2xl bg-canvas-elevated/95 backdrop-blur-xl border border-black/[0.08] dark:border-white/[0.08] shadow-2xl shadow-black/20 dark:shadow-black/50 p-1.5 animate-in fade-in zoom-in-95 duration-150"
          aria-labelledby={headId}
          onPointerLeave={() => focus.show(null)}
          onCloseAutoFocus={(e) => {
            if (!picked.current) return
            picked.current = false
            e.preventDefault()
          }}
        >
          <div id={headId} className="px-2 pt-1.5 pb-2 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-muted">
            {count.toLocaleString()}{unknown ? '+' : ''} more {noun}
          </div>
          <span id={hintId} className="sr-only">Enter shows it in its row; Right arrow or Shift+Enter shows it and opens it.</span>
          {searchable && (
            <label className="relative flex items-center mx-1 mb-1.5">
              <Search className="absolute left-2 w-3.5 h-3.5 text-ink-muted pointer-events-none" aria-hidden />
              <input
                autoFocus
                role="combobox"
                aria-expanded
                aria-autocomplete="list"
                aria-controls={listId}
                aria-activedescendant={listed.length > 0 ? optionId(at) : undefined}
                aria-describedby={hintId}
                value={query}
                onChange={(e) => { setQuery(e.target.value); setActive(0) }}
                onKeyDown={onListKey}
                placeholder={`Find in these ${noun}`}
                aria-label={`Find in these ${noun}`}
                className="w-full h-8 pl-7 pr-2 rounded-lg text-[12.5px] bg-black/[0.035] dark:bg-white/[0.06] border border-transparent focus:border-accent-lineage/40 outline-none text-ink placeholder:text-ink-muted"
              />
            </label>
          )}
          <div
            id={listId}
            role="listbox"
            aria-label={`More ${noun}`}
            aria-describedby={searchable ? undefined : hintId}
            // With a find box the focus stays there; without one, it is the list's.
            aria-activedescendant={!searchable && listed.length > 0 ? optionId(at) : undefined}
            tabIndex={searchable ? -1 : 0}
            onKeyDown={searchable ? undefined : onListKey}
            className="flex-1 min-h-0 overflow-auto custom-scrollbar rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent-lineage/30"
          >
            {listed.map((f, i) => <DeckRow key={f} id={f} optionId={optionId(i)} active={i === at} onPick={pick} />)}
            {listed.length === 0 && folded.length > 0 && <p className="px-2 py-3 text-[12px] text-ink-muted">None of these match.</p>}
          </div>
          {(unknown || deck.hidden! > 0) && (
            <div className="mt-1 pt-1.5 border-t border-black/[0.06] dark:border-white/[0.07]">
              {deck.capped && deck.parentId ? (
                <button type="button" className="w-full flex items-center gap-2 h-8 px-2 rounded-lg text-[12px] font-medium text-accent-lineage hover:bg-accent-lineage/10" onClick={() => { setOpen(false); actions.focusInside(deck.parentId!) }}>
                  <Focus className="w-3.5 h-3.5" /> {deck.full
                    ? `${deck.shown ? `Showing ${deck.shown.toLocaleString()} — the board is full` : 'The board is full'} · focus inside`
                    : `Showing ${deck.shown?.toLocaleString()} — focus inside for all`}
                </button>
              ) : deck.full ? (
                // The top of the board, with no room left: what it stands for is a search away.
                <button type="button" className="w-full flex items-center gap-2 h-8 px-2 rounded-lg text-[12px] font-medium text-accent-lineage hover:bg-accent-lineage/10" onClick={() => { setOpen(false); actions.showMore(deck.parentId) }}>
                  <Search className="w-3.5 h-3.5" /> The board is full — search to find one
                </button>
              ) : (
                <button type="button" className="w-full flex items-center gap-2 h-8 px-2 rounded-lg text-[12px] font-medium text-accent-lineage hover:bg-accent-lineage/10" onClick={() => { setOpen(false); actions.showMore(deck.parentId) }}>
                  <Plus className="w-3.5 h-3.5" /> {unknown ? 'Load more' : `Load ${deck.hidden!.toLocaleString()} more`}
                </button>
              )}
            </div>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}, sameBoardNode)
