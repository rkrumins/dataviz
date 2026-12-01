/**
 * The board's geometry, by density. Every size the layout uses comes from here — nothing is
 * measured from the DOM — so laying out is deterministic and a card never resizes the board
 * after it paints. Text that doesn't fit truncates; it never grows a card.
 */
import type { CanvasDensity } from '@/store/preferences'

export interface BoardTokens {
  /** A closed entity's card. */
  cardW: number
  cardH: number
  /** The least air above and below a card's words (they sit centred in it). */
  cardPad: number
  /** How many lines a card's name may take (one when its facts line is drawn). */
  titleLines: 1 | 2
  /** Whether a card has room for its facts line (tags, owner). */
  facts: boolean
  /** An open frame's header, and the space between its edge and what it holds. */
  frameHeader: number
  framePad: number
  /** One row of a rows card, and its footer ("+N more"). */
  rowH: number
  rowsFooter: number
  /** The "+N more" tile. */
  moreH: number
  /** Between layers along the reading direction (room for lines to run). */
  gapFlow: number
  /** Between siblings across it. */
  gapCross: number
  /** Between groups of linked siblings, and between columns of unlinked ones. */
  gapComponent: number
  /** Tree arrangement: from a card to the row of its children. */
  levelGap: number
}

const BY_DENSITY: Record<CanvasDensity, Omit<BoardTokens, 'gapFlow' | 'gapComponent' | 'levelGap'>> = {
  minimal: { cardW: 232, cardH: 44, cardPad: 5, titleLines: 1, facts: false, frameHeader: 36, framePad: 10, rowH: 22, rowsFooter: 26, moreH: 40, gapCross: 10 },
  compact: { cardW: 248, cardH: 60, cardPad: 8, titleLines: 1, facts: false, frameHeader: 40, framePad: 12, rowH: 24, rowsFooter: 28, moreH: 48, gapCross: 12 },
  comfortable: { cardW: 264, cardH: 76, cardPad: 10, titleLines: 2, facts: true, frameHeader: 44, framePad: 14, rowH: 28, rowsFooter: 30, moreH: 56, gapCross: 14 },
  spacious: { cardW: 280, cardH: 88, cardPad: 12, titleLines: 2, facts: true, frameHeader: 48, framePad: 16, rowH: 32, rowsFooter: 32, moreH: 64, gapCross: 16 },
}

/** The lines of a card's text column, each a fixed height (px): the name (per line), the
 *  technical identifier, the type line, the facts line — and the gap between two lines. */
export const CARD_LINE = { title: 18, id: 12, meta: 14, facts: 18, gap: 2 } as const

/** The technical persona's identifier line under a name (with its gap). */
export const ID_LINE_H = CARD_LINE.id + CARD_LINE.gap

export function boardTokens(density: CanvasDensity | undefined, opts: { idLine?: boolean } = {}): BoardTokens {
  const base = BY_DENSITY[density ?? 'comfortable'] ?? BY_DENSITY.comfortable
  const extra = opts.idLine ? ID_LINE_H : 0
  return {
    ...base,
    cardH: base.cardH + extra,
    frameHeader: base.frameHeader + extra,
    gapFlow: 120,
    gapComponent: 28,
    levelGap: 56,
  }
}

/** A key that changes exactly when the geometry does (for layout caches). */
export const tokensKey = (t: BoardTokens) =>
  `${t.cardW}x${t.cardH}|${t.frameHeader}|${t.framePad}|${t.rowH}|${t.rowsFooter}|${t.moreH}|${t.gapFlow}|${t.gapCross}|${t.gapComponent}|${t.levelGap}`
