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
  minimal: { cardW: 216, cardH: 40, frameHeader: 36, framePad: 10, rowH: 22, rowsFooter: 26, moreH: 40, gapCross: 10 },
  compact: { cardW: 232, cardH: 52, frameHeader: 40, framePad: 12, rowH: 24, rowsFooter: 28, moreH: 44, gapCross: 12 },
  comfortable: { cardW: 248, cardH: 64, frameHeader: 44, framePad: 14, rowH: 28, rowsFooter: 30, moreH: 52, gapCross: 14 },
  spacious: { cardW: 264, cardH: 76, frameHeader: 48, framePad: 16, rowH: 32, rowsFooter: 32, moreH: 60, gapCross: 16 },
}

/** The technical persona's identifier line under a name. */
export const ID_LINE_H = 14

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
