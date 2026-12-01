import { describe, expect, it } from 'vitest'
import type { CanvasDensity } from '@/store/preferences'
import { boardTokens, CARD_LINE } from '../layout/tokens'

const DENSITIES: CanvasDensity[] = ['minimal', 'compact', 'comfortable', 'spacious']

/** A card's words, stacked: its name (a line or two), its identifier, its type line, its facts. */
function wordsHeight({ titleLines, id, facts }: { titleLines: number; id: boolean; facts: boolean }) {
  const lines = [
    ...Array.from({ length: titleLines }, () => CARD_LINE.title),
    ...(id ? [CARD_LINE.id] : []),
    CARD_LINE.meta,
    ...(facts ? [CARD_LINE.facts] : []),
  ]
  // A name's lines sit together; the other lines are a gap apart.
  return lines.reduce((sum, h) => sum + h, 0) + (lines.length - titleLines) * CARD_LINE.gap
}

describe('card tokens', () => {
  it.each(DENSITIES)('a %s card holds every line it can draw, with its air above and below', (density) => {
    for (const id of [false, true]) {
      const t = boardTokens(density, { idLine: id })
      for (const facts of t.facts ? [false, true] : [false]) {
        // The name takes one line when the facts line is drawn.
        const titleLines = facts ? 1 : t.titleLines
        expect(wordsHeight({ titleLines, id, facts }) + 2 * t.cardPad, `${density}, id ${id}, facts ${facts}`).toBeLessThanOrEqual(t.cardH)
      }
    }
  })

  it('draws the facts line only where it has room', () => {
    expect(DENSITIES.filter((d) => boardTokens(d).facts)).toEqual(['comfortable', 'spacious'])
  })

  it('makes room for the identifier line', () => {
    for (const d of DENSITIES) expect(boardTokens(d, { idLine: true }).cardH - boardTokens(d).cardH).toBe(CARD_LINE.id + CARD_LINE.gap)
  })
})
