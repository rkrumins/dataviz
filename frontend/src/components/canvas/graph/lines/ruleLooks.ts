/**
 * The board's lines the view's display rules paint, and how: a line is painted for any
 * relationship it stands for (`BoardLine.members`) that a rule styling relationships matches — the
 * Context View's rule (`memberRuleLooks`, `ruleLines.ts`): a roll-up stands for every relationship
 * between two containers, matched or not, so it is painted only for the real ones it carries.
 *
 * Each look unchanged since the last time keeps its object, so a line whose look did not change is
 * handed the same prop and does not re-render when a rule's answer lands or the board changes.
 */
import type { DisplayRuleTag } from '@/store/displayRuleMatchStore'
import { memberRuleLooks, type RuleLineLook } from '../../ruleLines'
import type { BoardLine } from '../model/lines'

const NO_LOOKS: ReadonlyMap<string, RuleLineLook> = new Map()

const sameLook = (a: RuleLineLook, b: RuleLineLook) =>
  a.color === b.color && a.dash === b.dash && a.width === b.width
  && a.chips.length === b.chips.length && a.chips.every((c, i) => c === b.chips[i])

export class RuleLookMemory {
  private last: ReadonlyMap<string, RuleLineLook> = NO_LOOKS

  looks(
    rules: ReadonlyArray<DisplayRuleTag>,
    matchesByRule: ReadonlyMap<string, ReadonlySet<string>>,
    lines: readonly BoardLine[],
  ): ReadonlyMap<string, RuleLineLook> {
    // Most views paint no line: nothing to walk.
    if (!rules.some((r) => r.target === 'relationships' && matchesByRule.get(r.id)?.size)) return (this.last = NO_LOOKS)
    const next = memberRuleLooks(rules, matchesByRule, lines.map((l) => ({ id: l.id, data: { members: l.members } })))
    const kept = new Map<string, RuleLineLook>()
    for (const [id, look] of next) {
      const was = this.last.get(id)
      kept.set(id, was && sameLook(was, look) ? was : look)
    }
    return (this.last = kept)
  }
}
