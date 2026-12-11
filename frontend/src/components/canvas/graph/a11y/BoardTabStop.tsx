/**
 * The board's one tab stop, and focus that never falls to the page.
 *
 * Every card and tile is focusable but out of the tab order (`tabIndex` −1, a constant of its
 * node: toFlow). This puts the cursor's active card in it — written on the element, so a key that
 * moves the stop costs two attributes and no node — and puts it back when culling draws the card
 * again. While the active card isn't drawn, the board itself (React Flow's root, "Graph board")
 * takes the stop: Tab into it hands focus on to the card (useBoardKeys).
 *
 * It also focuses a card asked for (`cursor.focus`) once it is drawn, and gives up after
 * `GIVE_UP_MS`: focus goes to the board, and `onGaveUp` says so — unless the action that asked came
 * from where focus no longer is (the reader took it elsewhere meanwhile), which is left alone. And
 * it keeps focus on the board when what had it goes:
 *  - a control in a card (its pill, as the card becomes a frame or a frame a card): the card's
 *    control of the same part (`data-gx-part`), else the card;
 *  - the card, drawn again (culled by a pan, or remounted): it gets focus back;
 *  - the card, culled by the board narrowing beside it (a selection opens the details drawer, and
 *    a key selects) — one the board, as big as when the card was last in view, would still show:
 *    it is brought back into view, and so gets focus back; a card asked for whose camera move the
 *    board's narrowing undid is reached again;
 *  - the card, gone from the board (closed, deleted, folded into a deck) or drawn as nothing (a
 *    pass-through): what it holds drawn in its place (Flow draws an open container as its cards),
 *    else its nearest sibling, else what holds it.
 * Never against the camera's move — a card the reader panned away from waits to be drawn again, though
 * the board had narrowed beside it before (a click that opened the drawer, then a pan), and
 * while the board moves its own camera (a trace's way back) a card is reached only from where that
 * move lands, if it isn't drawn there — never a selection, and only while focus is the board's: once
 * the reader takes it off the board, what had it no longer pulls it back.
 */
import { useEffect } from 'react'
import { useStore, useStoreApi } from '@xyflow/react'
import { useBoardCursor, type FocusWish } from '../state/boardCursor'
import { useStableCallback } from '../useStableCallback'
import type { VisibleTree } from '../model/types'
import type { Box } from '../layout/board'

/** How long a card asked for may take to be drawn before focus settles on the board. */
export const GIVE_UP_MS = 1500

const quoted = (id: string) => id.replace(/["\\]/g, '\\$&').replace(/\n/g, '\\a ')
/** The node element drawn for `id`, if it is drawn. */
function nodeElement(root: ParentNode, id: string): HTMLElement | null {
  return root.querySelector<HTMLElement>(`.react-flow__node[data-id="${quoted(id)}"]`)
}

export interface BoardTabStopProps {
  /** What the board draws now: where a lost card's siblings and holders are. */
  board: () => { tree: VisibleTree; boxOf: (id: string) => Box | undefined }
  /** A card asked for was not drawn in time. */
  onGaveUp?: (id: string) => void
  /** Bring a card on screen, with the camera's least move. */
  reach?: (id: string) => void
  /** How long the board's own camera move still has to run, in ms (none: 0 or less). */
  moving?: () => number
}

export function BoardTabStop({ board, onGaveUp, reach, moving }: BoardTabStopProps) {
  const cursor = useBoardCursor()
  const pane = useStore((s) => s.domNode)
  const store = useStoreApi()
  const boardNow = useStableCallback(board)
  const gaveUp = useStableCallback((id: string) => onGaveUp?.(id))
  const reachNow = useStableCallback((id: string) => reach?.(id))
  const movingFor = useStableCallback(() => moving?.() ?? 0)

  useEffect(() => {
    if (!pane) return
    let stop: HTMLElement | null = null
    let timer: ReturnType<typeof setTimeout> | null = null
    let landing: ReturnType<typeof setTimeout> | null = null
    // The card with focus, the control in it that has it (`inner`: the card itself, else one of its
    // own), and where the card was: if either goes, what is nearest takes focus. `size` is the
    // board's size when the card was last in view.
    let watched: {
      id: string; el: HTMLElement; inner: HTMLElement; part: string | null; parent: string | null; at: Box | undefined
      size: Size
    } | null = null
    /** The board's size, as laid out: a change culls cards with no camera move. */
    const sizeOf = (): Size => ({ w: pane.clientWidth, h: pane.clientHeight })
    const same = (a: Size, b: Size) => a.w === b.w && a.h === b.h
    /** Whether a board `size` big would show `box`, the camera where it is now (React Flow draws a
     *  card any part of which is in view). */
    const inView = (box: Box, size: Size) => {
      const [x, y, zoom] = store.getState().transform
      const left = box.x * zoom + x
      const top = box.y * zoom + y
      return left < size.w && left + box.w * zoom > 0 && top < size.h && top + box.h * zoom > 0
    }
    const focus = (el: HTMLElement) => el.focus({ preventScroll: true })
    const toPane = () => {
      pane.setAttribute('tabindex', '0')
      focus(pane)
    }
    /** Bring `id` into view — but while the board moves its own camera, not against it: once the
     *  move has landed (and a frame), and only if the card isn't drawn there. */
    const reachCard = (id: string) => {
      const left = movingFor()
      if (left <= 0) { reachNow(id); return }
      if (landing) clearTimeout(landing)
      landing = setTimeout(() => {
        landing = null
        if (!nodeElement(pane, id)) reachCard(id)
      }, left + 50)
    }
    /** Focus fell to the page: what had it went. */
    const fell = () => document.activeElement == null || document.activeElement === document.body
    /** A card asked for may take focus: the board's own keys asked, or focus is where the action that
     *  asked found it, or fell to the page, or is on the board. */
    const mayTake = (want: FocusWish) => {
      const now = document.activeElement
      return want.from === undefined || now === want.from || fell() || pane.contains(now)
    }
    const giveUp = (want: FocusWish) => {
      timer = null
      if (cursor.want !== want || nodeElement(pane, want.id)) return
      cursor.settle()
      if (!mayTake(want)) return
      // Drawn after all, while the board still has focus: it has it then.
      cursor.hold(want.id)
      toPane()
      gaveUp(want.id)
    }
    const apply = () => {
      const id = cursor.active
      const el = id ? nodeElement(pane, id) : null
      if (stop !== el) {
        if (stop?.isConnected) stop.setAttribute('tabindex', '-1')
        stop = el
      }
      if (el && el.tabIndex !== 0) el.setAttribute('tabindex', '0')
      const want = cursor.want
      if (want) {
        const w = nodeElement(pane, want.id)
        if (w) {
          cursor.settle()
          cursor.hold(null)
          if (mayTake(want)) focus(w)
        } else if (!timer) {
          timer = setTimeout(() => giveUp(want), Math.max(0, GIVE_UP_MS - (performance.now() - want.at)))
        }
      } else if (cursor.holding && document.activeElement === pane) {
        // The card the board held focus for is drawn again: it has it back.
        const back = nodeElement(pane, cursor.holding)
        if (back) {
          cursor.hold(null)
          focus(back)
        }
      }
      if (!el || document.activeElement === pane) {
        if (pane.tabIndex !== 0) pane.setAttribute('tabindex', '0')
      } else if (pane.hasAttribute('tabindex')) {
        pane.removeAttribute('tabindex')
      }
    }
    // What had focus went. A control in a card that is still there: the card's control of the same
    // part takes it, else the card. The card: drawn again later (a pan culled it), the board holds
    // focus for it; gone (or drawn as nothing), what it holds drawn in its place, else its nearest
    // sibling drawn, else the nearest container drawn that held it, else the board.
    const keep = () => {
      const w = watched
      if (!w) return
      const connected = w.el.isConnected
      // A pass-through draws nothing of its own: the one it holds carries its name.
      const blank = connected && w.el.getAttribute('aria-hidden') === 'true'
      if (connected && !blank) {
        if (w.inner === w.el || w.inner.isConnected || !fell()) return
        const again = w.part ? w.el.querySelector<HTMLElement>(`[data-gx-part="${w.part}"]`) : null
        focus(again ?? w.el)
        return
      }
      if (!connected && !fell()) return
      if (blank && !fell() && !w.el.contains(document.activeElement)) return
      watched = null
      const { tree, boxOf } = boardNow()
      if (!connected) {
        const back = nodeElement(pane, w.id)
        if (back) { focus(back); return }
        const box = boxOf(w.id)
        if (box) {
          cursor.hold(w.id)
          toPane()
          // Culled by the board narrowing, not by a pan — the board as big as when the card was last
          // in view would show it still: back into view, and focus comes with it.
          if (!same(sizeOf(), w.size) && inView(box, w.size)) reachCard(w.id)
          return
        }
      }
      const drawn = (id: string) => nodeElement(pane, id) != null
      const next = firstInside(tree, boxOf, w.id, drawn) ?? nearest(tree, boxOf, w.parent, w.at, drawn)
      if (next) {
        cursor.setActive(next)
        focus(nodeElement(pane, next)!)
        return
      }
      const drawnLater = nearest(tree, boxOf, w.parent, w.at, (id) => boxOf(id) != null)
      if (drawnLater) cursor.setActive(drawnLater)
      toPane()
    }
    const onFocusIn = (e: FocusEvent) => {
      const inner = e.target as HTMLElement
      const el = inner.closest<HTMLElement>('.react-flow__node')
      if (!el || !pane.contains(el)) return
      const id = el.dataset.id
      if (!id) return
      const { tree, boxOf } = boardNow()
      const part = inner === el ? null : inner.closest<HTMLElement>('[data-gx-part]')?.dataset.gxPart ?? null
      watched = { id, el, inner, part, parent: tree.items.get(id)?.parentId ?? null, at: boxOf(id), size: sizeOf() }
    }
    // Focus taken off the board — not by what had it going, which leaves it on the page: what had it
    // no longer pulls focus back to the board.
    const onFocusOut = (e: FocusEvent) => {
      const was = e.target as Element
      queueMicrotask(() => {
        if (was.isConnected && !pane.contains(document.activeElement)) watched = null
      })
    }
    const observer = new MutationObserver(() => {
      keep()
      apply()
    })
    observer.observe(pane, { childList: true, subtree: true })
    // The board narrowed (or grew). The card with focus still in view at its new size: a culling
    // later is a pan's, not this narrowing's. A card asked for that isn't drawn yet: the move that was
    // to bring it on screen was made for the old size, so it is made again for this one.
    let size = sizeOf()
    const resized = new ResizeObserver(() => {
      const now = sizeOf()
      if (same(now, size)) return
      size = now
      const w = watched
      const box = w ? boardNow().boxOf(w.id) : undefined
      if (w && box && inView(box, now)) w.size = now
      const want = cursor.want
      if (want && !nodeElement(pane, want.id)) reachCard(want.id)
    })
    resized.observe(pane)
    pane.addEventListener('focusin', onFocusIn)
    pane.addEventListener('focusout', onFocusOut)
    const off = cursor.subscribe(apply)
    apply()
    return () => {
      off()
      observer.disconnect()
      resized.disconnect()
      pane.removeEventListener('focusin', onFocusIn)
      pane.removeEventListener('focusout', onFocusOut)
      if (timer) clearTimeout(timer)
      if (landing) clearTimeout(landing)
    }
  }, [pane, store, cursor, boardNow, gaveUp, reachNow, movingFor])
  return null
}

interface Size { w: number; h: number }

/** Whether the keyboard stops on `id`: not a row or a skeleton, nor a pass-through (an open
 *  container drawing only the one it holds, whose header the one inside carries). Decks and chips
 *  are not in the tree, and are stops. */
function isStop(tree: VisibleTree, id: string): boolean {
  const item = tree.items.get(id)
  if (!item) return true
  if (item.kind === 'row' || item.kind === 'skeleton') return false
  return !(item.kind === 'entity' && item.passThrough && item.display === 'frame')
}

/** The stops among `ids`, a pass-through read as what it holds. */
function stopsIn(tree: VisibleTree, ids: readonly string[], depth = 0): string[] {
  const out: string[] = []
  for (const id of ids) {
    if (isStop(tree, id)) out.push(id)
    else if (depth < 64 && tree.items.get(id)?.kind === 'entity') out.push(...stopsIn(tree, tree.children.get(id) ?? [], depth + 1))
  }
  return out
}

/** What `id` holds that the board draws: the first, top to bottom then left to right. */
function firstInside(
  tree: VisibleTree,
  boxOf: (id: string) => Box | undefined,
  id: string,
  ok: (id: string) => boolean,
): string | null {
  let first: string | null = null
  let at: Box | undefined
  for (const kid of stopsIn(tree, tree.children.get(id) ?? [])) {
    const box = boxOf(kid)
    if (!box || !ok(kid)) continue
    if (!at || box.y < at.y || (box.y === at.y && box.x < at.x)) { first = kid; at = box }
  }
  return first
}

/** What takes focus from a card that went: among what held it (`parent`, then what holds that…),
 *  the child that read after where it was (top to bottom, left to right), else the one before;
 *  else that holder itself. `ok` says which may take it. */
function nearest(
  tree: VisibleTree,
  boxOf: (id: string) => Box | undefined,
  parent: string | null,
  at: Box | undefined,
  ok: (id: string) => boolean,
): string | null {
  let holder = parent
  for (let guard = 0; guard < 128; guard++) {
    const kids = stopsIn(tree, holder == null ? tree.roots : tree.children.get(holder) ?? [])
      .filter((id) => boxOf(id) && ok(id))
    if (kids.length > 0) {
      if (!at) return kids[0]
      const place = (id: string) => boxOf(id)!
      const sorted = [...kids].sort((a, b) => (place(a).y - place(b).y) || (place(a).x - place(b).x))
      return sorted.find((id) => place(id).y > at.y || (place(id).y === at.y && place(id).x > at.x)) ?? sorted[sorted.length - 1]
    }
    if (holder == null) return null
    if (isStop(tree, holder) && boxOf(holder) && ok(holder)) return holder
    holder = tree.items.get(holder)?.parentId ?? null
  }
  return null
}
