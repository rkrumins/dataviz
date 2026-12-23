/**
 * How the view's display rules paint an entity on the board — a tint, a frame and chips — read
 * from the rules' answers (`displayRuleMatchStore`, which the engine fills). Per card, two shallow
 * selectors: a rule's answer landing re-renders the cards whose look it changed and no other. A
 * rows card reads all its rows' looks through ONE selector (a table may draw a hundred columns).
 *
 * A change mark is what a card says first: while it wears one, no rule tints or frames it — its
 * chips still show (as the Context View's rows).
 */
import { useMemo, type CSSProperties } from 'react'
import {
  lookOf, tagsOf, useDisplayRuleLook, useDisplayRuleMatchStore, useDisplayRuleTags,
  type DisplayRuleLook, type DisplayRuleMatchState, type DisplayRuleTag,
} from '@/store/displayRuleMatchStore'

export interface RuleLook {
  look: DisplayRuleLook
  tags: ReadonlyArray<DisplayRuleTag>
}

const NO_LOOK: DisplayRuleLook = Object.freeze({})
const NO_TAGS: ReadonlyArray<DisplayRuleTag> = Object.freeze([])

/** A card's, an island's or a section's look; `marked`: it wears a change mark. */
export function useRuleLook(id: string, marked: boolean): RuleLook {
  return { look: useDisplayRuleLook(marked ? undefined : id), tags: useDisplayRuleTags(id) }
}

/** One row's look as a string — '' when no rule paints it — so a rows card's one selector answers
 *  a primitive and the card re-renders only when one of its rows' looks changes. */
function rowKey(state: DisplayRuleMatchState, id: string): string {
  const look = lookOf(state, id)
  const tags = tagsOf(state, id)
  if (look.fillColor === undefined && look.frameKind === undefined && tags.length === 0) return ''
  return [look.fillColor ?? '', look.frameKind ?? '', look.frameColor ?? '', tags.map((t) => t.id).join(',')].join('\u0001')
}

/** A rows card's rows' looks, in their order (undefined where no rule paints a row). A row's
 *  change mark is its own to apply (`ruleAttributes`). */
export function useRowRuleLooks(rowIds: readonly string[]): ReadonlyArray<RuleLook | undefined> {
  const key = useDisplayRuleMatchStore((s) => (s.ruleMeta.length === 0 ? '' : rowIds.map((id) => rowKey(s, id)).join('\n')))
  const meta = useDisplayRuleMatchStore((s) => s.ruleMeta)
  return useMemo(() => {
    if (key === '') return []
    return key.split('\n').map((row) => {
      if (row === '') return undefined
      const [fill, kind, frame, ids] = row.split('\u0001')
      const look: DisplayRuleLook = fill || kind
        ? { ...(fill ? { fillColor: fill } : {}), ...(kind ? { frameKind: kind as 'solid' | 'dashed', frameColor: frame } : {}) }
        : NO_LOOK
      const tags = ids ? ids.split(',').flatMap((id) => meta.filter((m) => m.id === id)) : NO_TAGS
      return { look, tags }
    })
  }, [key, meta])
}

/** What a painted root carries: `data-gx-rule-fill` with `--gx-rule-fill` (the tint, board.css),
 *  `data-gx-rule-frame` (solid | dashed) with `--gx-rule-frame` (the frame's colour). */
export function ruleAttributes(look: DisplayRuleLook | undefined): {
  attrs: { 'data-gx-rule-fill'?: ''; 'data-gx-rule-frame'?: 'solid' | 'dashed' }
  style: CSSProperties
} {
  if (!look || (look.fillColor === undefined && look.frameKind === undefined)) return NONE
  return {
    attrs: {
      ...(look.fillColor ? { 'data-gx-rule-fill': '' as const } : {}),
      ...(look.frameKind ? { 'data-gx-rule-frame': look.frameKind } : {}),
    },
    style: {
      ...(look.fillColor ? { '--gx-rule-fill': look.fillColor } : {}),
      ...(look.frameKind ? { '--gx-rule-frame': look.frameColor } : {}),
    } as CSSProperties,
  }
}
const NONE = Object.freeze({ attrs: {}, style: {} })
