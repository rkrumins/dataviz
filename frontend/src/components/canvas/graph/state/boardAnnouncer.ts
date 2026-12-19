/**
 * The board's status region (R8.2): what an action changed, said to a screen reader — a container
 * opened or closed, more of one shown, where a go-to landed or the board is focused inside, the
 * arrangement, a trace begun and left, a selection of several, a card focus could not reach. A
 * focus move is not said here (a card's name and description are read as it takes focus), nor what
 * a notice or a trace's progress says already: each is a live region of its own.
 *
 * One element, written directly and never rendered again: emptied, then given the words a moment
 * later, so the same words said twice are read twice. Of several said at once, the last is read.
 */

/** How long the region stays empty before it takes the words. */
export const SAY_AFTER_MS = 100

export class BoardAnnouncer {
  private region: HTMLElement | null = null
  private timer: ReturnType<typeof setTimeout> | null = null

  /** The region's element (a ref callback): null once it is gone. */
  attach = (el: HTMLElement | null) => {
    this.region = el
  }

  say = (text: string) => {
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
    const region = this.region
    if (!region) return
    region.textContent = ''
    this.timer = setTimeout(() => {
      this.timer = null
      if (this.region === region) region.textContent = text
    }, SAY_AFTER_MS)
  }
}
