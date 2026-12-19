/**
 * Lines are drawn over island and section headers (LineLayer), so a line's hit stroke would take a
 * press meant for what it crosses: an open container's header, and a card's or a header's controls
 * (its pill, tools, grip, link handle). There, the line yields — on hover (GraphBoard) and on a
 * click it takes all the same (LineLayer).
 */

/** What a line yields the pointer to where it crosses it. */
export const YIELDS_TO = '.gx-frame__header, .react-flow__node button'

/** What a line crossing this spot yields to (`YIELDS_TO`), the first thing beneath the lines there;
 *  null where it crosses anything else. */
export function beneathLine(x: number, y: number): HTMLElement | null {
  // Without layout (jsdom) there is nothing beneath.
  for (const el of document.elementsFromPoint?.(x, y) ?? []) {
    if (el.closest('.gx-lines')) continue
    return el.closest<HTMLElement>(YIELDS_TO)
  }
  return null
}
