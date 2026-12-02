// Apart from ViewCardOverflowMenu so that file exports only components (fast refresh).

/** Space kept between the menu and the window's edges, and between the menu and its button. */
const EDGE = 8
const GAP = 4

/**
 * Where a menu of `size` goes for a button at `anchor`: right edges aligned, below
 * the button, or above when below has less room than it needs and above has more.
 * Never past the window's edges; `maxHeight` is the room on the side it opens to.
 */
export function placeMenu(
  anchor: { top: number; bottom: number; right: number },
  size: { width: number; height: number },
  view: { width: number; height: number },
): { top: number; left: number; maxHeight: number } {
  const below = view.height - EDGE - anchor.bottom - GAP
  const above = anchor.top - GAP - EDGE
  const up = size.height > below && above > below
  const maxHeight = Math.max(0, up ? above : below)
  const top = up ? anchor.top - GAP - Math.min(size.height, maxHeight) : anchor.bottom + GAP
  const left = Math.max(EDGE, Math.min(anchor.right - size.width, view.width - EDGE - size.width))
  return { top, left, maxHeight }
}
