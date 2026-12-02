/**
 * Where a dropdown goes against the thing that opened it. Pure, so it is tested without a
 * layout engine; `AnchoredPanel` measures and applies it.
 */

/** Space kept between a panel and the window's edges. */
const EDGE = 8

export type PanelSide = 'bottom' | 'top'
export type PanelAlign = 'start' | 'end' | 'center'

export interface PanelPlacement {
  top: number
  left: number
  /** The room on the side it opened to: past this, the panel scrolls inside itself. */
  maxHeight: number
  side: PanelSide
}

/**
 * On its preferred `side` of the anchor, or the other side when the preferred one has less
 * room than the panel needs and the other has more. `align` lines up the anchor's start
 * (left) or end (right) edge, or centres on it. Never past the window's edges.
 */
export function placePanel(
  anchor: { top: number; bottom: number; left: number; right: number },
  size: { width: number; height: number },
  view: { width: number; height: number },
  { side = 'bottom', align = 'start', offset = 4 }: { side?: PanelSide; align?: PanelAlign; offset?: number } = {},
): PanelPlacement {
  const below = view.height - EDGE - anchor.bottom - offset
  const above = anchor.top - offset - EDGE
  const [want, other] = side === 'top' ? [above, below] : [below, above]
  const flip = size.height > want && other > want
  const opensUp = (side === 'top') !== flip
  const maxHeight = Math.max(0, opensUp ? above : below)
  const top = opensUp ? anchor.top - offset - Math.min(size.height, maxHeight) : anchor.bottom + offset
  const x = align === 'end' ? anchor.right - size.width
    : align === 'center' ? (anchor.left + anchor.right - size.width) / 2
      : anchor.left
  const left = Math.max(EDGE, Math.min(x, view.width - EDGE - size.width))
  return { top, left, maxHeight, side: opensUp ? 'top' : 'bottom' }
}
