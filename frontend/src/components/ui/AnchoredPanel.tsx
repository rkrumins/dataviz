/**
 * AnchoredPanel — the one way a dropdown, menu or suggestion list opens from its trigger.
 *
 * WHY: a panel drawn as `absolute top-full` inside its trigger's wrapper is clipped by every
 * `overflow-hidden` or scrolling box above it — a card, a table, a drawer, a dialog body. A
 * menu taller than its card was cut off at the card's edge, and an `overflow-hidden` box
 * cannot be scrolled, so its last options were out of reach. Nothing in the panel's own
 * classes can fix that.
 *
 * HOW: the panel is lifted into the browser's TOP LAYER (a manual popover), which no
 * ancestor's overflow, transform or z-index can clip or cover, and placed against its
 * anchor: on its preferred side, or the other when that has more room; never past the
 * window; its height held to the room the window leaves, scrolling inside itself past
 * that. It is placed before paint, and again whenever anything scrolls, the window resizes
 * or the panel or anchor changes size, so the page keeps scrolling with it open and the
 * panel stays with its trigger. A trigger scrolled out of sight takes its panel with it.
 *
 * It STAYS WHERE IT IS IN THE DOM. Only its rendering moves: click-outside checks
 * (`ref.contains`), React events, `:hover` on its card, focus order and inherited text
 * styles all behave exactly as they did with an in-flow panel. Browsers without the
 * Popover API (before 2024) get the in-flow panel they had, placed the same way.
 *
 * USE: render it where the old panel was, without the positioning classes (`absolute`,
 * `top-full`, `mt-*`, `left-0`/`right-0`, `z-*`). It opens from the element it is
 * rendered in unless `anchorRef` says otherwise.
 */
import { useCallback, useLayoutEffect, useRef, type HTMLAttributes, type Ref, type RefObject } from 'react'
import { cn } from '@/lib/utils'
import { placePanel, type PanelAlign, type PanelSide } from './placePanel'

const TOP_LAYER = typeof HTMLElement !== 'undefined' && typeof HTMLElement.prototype.showPopover === 'function'

export interface AnchoredPanelProps extends HTMLAttributes<HTMLDivElement> {
  /** What it opens from. Default: the element it is rendered inside. */
  anchorRef?: RefObject<HTMLElement | null>
  /** The side it prefers; it opens on the other when that has more room. Default `bottom`. */
  side?: PanelSide
  /** Which edges line up with the anchor's. Default `start`. */
  align?: PanelAlign
  /** Gap to the anchor, px. Default 4. */
  offset?: number
  /** The anchor's width: `exact` for a field's suggestions, `min` for at least as wide. */
  matchWidth?: 'exact' | 'min'
  ref?: Ref<HTMLDivElement>
}

/** Whether any of `el` shows through the boxes that clip it. */
function inSight(el: Element): boolean {
  const r = el.getBoundingClientRect()
  let top = 0, left = 0, bottom = window.innerHeight, right = window.innerWidth
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const s = getComputedStyle(p)
    if (s.overflowX === 'visible' && s.overflowY === 'visible') continue
    const c = p.getBoundingClientRect()
    top = Math.max(top, c.top); left = Math.max(left, c.left)
    bottom = Math.min(bottom, c.bottom); right = Math.min(right, c.right)
  }
  return r.bottom > top && r.top < bottom && r.right > left && r.left < right
}

export function AnchoredPanel({
  anchorRef, side = 'bottom', align = 'start', offset = 4, matchWidth, ref, className, style, ...rest
}: AnchoredPanelProps) {
  const own = useRef<HTMLDivElement | null>(null)
  const setRef = useCallback((node: HTMLDivElement | null) => {
    own.current = node
    if (typeof ref === 'function') ref(node)
    else if (ref) ref.current = node
  }, [ref])

  useLayoutEffect(() => {
    const el = own.current
    const anchorOf = () => anchorRef?.current ?? el?.parentElement ?? null
    if (!el) return
    if (TOP_LAYER) el.showPopover()
    // A cap of its own (`max-h-72`) still holds: read it before the room is written over it.
    const ownCap = parseFloat(getComputedStyle(el).maxHeight) || Infinity

    const place = () => {
      const anchorEl = anchorOf()
      if (!anchorEl) return
      const anchor = anchorEl.getBoundingClientRect()
      if (matchWidth === 'exact') el.style.width = `${anchor.width}px`
      else if (matchWidth === 'min') el.style.minWidth = `${anchor.width}px`
      const size = {
        width: el.offsetWidth,
        // Its whole content, not the height a previous placement held it to.
        height: Math.min(ownCap, el.scrollHeight + el.offsetHeight - el.clientHeight),
      }
      const at = placePanel(anchor, size, { width: window.innerWidth, height: window.innerHeight }, { side, align, offset })
      let { top, left } = at
      if (!TOP_LAYER) {
        // In flow: relative to the box it is positioned in, scrolled with it.
        const box = el.offsetParent ?? document.documentElement
        const b = box.getBoundingClientRect()
        top += box.scrollTop - b.top - box.clientTop
        left += box.scrollLeft - b.left - box.clientLeft
      }
      el.style.top = `${top}px`
      el.style.left = `${left}px`
      el.style.maxHeight = `${Math.min(ownCap, at.maxHeight)}px`
      el.dataset.side = at.side
      if (TOP_LAYER) el.style.visibility = inSight(anchorEl) ? '' : 'hidden'
    }

    place()
    window.addEventListener('scroll', place, true)
    window.addEventListener('resize', place)
    const sizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(place)
    sizes?.observe(el)
    const anchorEl = anchorOf()
    if (anchorEl) sizes?.observe(anchorEl)
    return () => {
      window.removeEventListener('scroll', place, true)
      window.removeEventListener('resize', place)
      sizes?.disconnect()
      if (TOP_LAYER && el.isConnected) el.hidePopover()
    }
  }, [anchorRef, side, align, offset, matchWidth])

  return (
    <div
      ref={setRef}
      popover={TOP_LAYER ? 'manual' : undefined}
      className={cn('anchored-panel overscroll-contain', TOP_LAYER ? 'fixed' : 'absolute z-50', className)}
      style={{ overflowY: 'auto', ...style }}
      {...rest}
    />
  )
}
