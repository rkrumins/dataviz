/**
 * The board's geometry, by density. Every size the layout uses comes from here — nothing is
 * measured from the DOM — so laying out is deterministic and a card never resizes the board
 * after it paints. Text that doesn't fit truncates; it never grows a card.
 */
import type { CanvasDensity } from '@/store/preferences'
import type { VisibleEntity } from '../model/types'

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
  /** An island's band for its label tab, and the space between its edge and what it holds. */
  islandTab: number
  islandPad: number
  /** A section's title row (open containers from the third level down), and its inset. */
  sectionTitle: number
  sectionPad: number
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
  /** Tree arrangement: from a card to the row of its children (room for its branches to curve). */
  levelGap: number
  /** Tree: an open entity's summary card — wider, and a row of what it holds and where its lineage
   *  goes below its words. */
  heroW: number
  heroH: number
}

const BY_DENSITY: Record<CanvasDensity, Omit<BoardTokens, 'gapFlow' | 'gapComponent' | 'levelGap' | 'heroW' | 'heroH'>> = {
  minimal: { cardW: 232, cardH: 44, cardPad: 5, titleLines: 1, facts: false, islandTab: 30, islandPad: 8, sectionTitle: 26, sectionPad: 2, rowH: 22, rowsFooter: 26, moreH: 40, gapCross: 10 },
  compact: { cardW: 248, cardH: 60, cardPad: 8, titleLines: 1, facts: false, islandTab: 32, islandPad: 10, sectionTitle: 28, sectionPad: 3, rowH: 24, rowsFooter: 28, moreH: 48, gapCross: 12 },
  comfortable: { cardW: 264, cardH: 76, cardPad: 10, titleLines: 2, facts: true, islandTab: 36, islandPad: 12, sectionTitle: 30, sectionPad: 4, rowH: 28, rowsFooter: 30, moreH: 56, gapCross: 14 },
  spacious: { cardW: 280, cardH: 88, cardPad: 12, titleLines: 2, facts: true, islandTab: 40, islandPad: 14, sectionTitle: 32, sectionPad: 4, rowH: 32, rowsFooter: 32, moreH: 64, gapCross: 16 },
}

/** The lines of a card's text column, each a fixed height (px): Flow's path chip, the name (per
 *  line), the technical identifier, the type line, the facts line — and the gap between two. */
export const CARD_LINE = { path: 16, title: 18, id: 12, meta: 14, facts: 18, gap: 2 } as const

/** The technical persona's identifier line under a name (with its gap). */
export const ID_LINE_H = CARD_LINE.id + CARD_LINE.gap
/** Flow's path chip above a name (with its gap). */
export const PATH_LINE_H = CARD_LINE.path + CARD_LINE.gap
/** A summary card's row of figures (what it holds, its lineage in and out, its owner), with the
 *  hairline above it; and how much wider it is than a card. */
export const KPI_ROW_H = 34
const HERO_EXTRA_W = 56

export function boardTokens(density: CanvasDensity | undefined, opts: { idLine?: boolean; pathLine?: boolean } = {}): BoardTokens {
  const base = BY_DENSITY[density ?? 'comfortable'] ?? BY_DENSITY.comfortable
  const extra = (opts.idLine ? ID_LINE_H : 0) + (opts.pathLine ? PATH_LINE_H : 0)
  return {
    ...base,
    cardH: base.cardH + extra,
    gapFlow: 120,
    gapComponent: 28,
    levelGap: 72,
    heroW: base.cardW + HERO_EXTRA_W,
    heroH: base.cardH + extra + KPI_ROW_H,
  }
}

/** A key that changes exactly when the geometry does (for layout caches). */
export const tokensKey = (t: BoardTokens) =>
  `${t.cardW}x${t.cardH}|${t.heroW}x${t.heroH}|${t.islandTab}|${t.islandPad}|${t.sectionTitle}|${t.sectionPad}|${t.rowH}|${t.rowsFooter}|${t.moreH}|${t.gapFlow}|${t.gapCross}|${t.gapComponent}|${t.levelGap}`

/** An open container's chrome: the band above what it holds (`header`), the inset around it
 *  (`pad`), and the height of its label (where its own lines meet it). An island has a tab, a
 *  section (third level and down) a title row, and a pass-through none: its island's tab names it. */
export interface FrameChrome { header: number; pad: number; label: number }

export function frameChrome(entity: Pick<VisibleEntity, 'passThrough' | 'level'>, t: BoardTokens): FrameChrome {
  const section = entity.level >= 3
  const label = section ? t.sectionTitle : t.islandTab
  if (entity.passThrough) return { header: 0, pad: 0, label }
  return section ? { header: t.sectionTitle, pad: t.sectionPad, label } : { header: t.islandTab, pad: t.islandPad, label }
}
