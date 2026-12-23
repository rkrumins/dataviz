/**
 * axe-core in jsdom: what an automated accessibility check finds on a rendered surface.
 *
 * Two rules are off because jsdom can't judge them: colour contrast needs layout and paint, and
 * "region" wants every piece of a page inside a landmark, which a component mounted alone never
 * is. The browser checks (graph-shot.mjs) run every rule.
 */
import axe from 'axe-core'
import { expect } from 'vitest'

const OFF = { 'color-contrast': { enabled: false }, region: { enabled: false } }

export interface AxeFinding {
  rule: string
  impact: string | null
  help: string
  /** Each element it was found on. */
  nodes: Element[]
}

/** A finding still there on purpose: its rule, the elements it may be found on (a selector), and
 *  why — which change takes it away. */
export interface KnownFinding {
  rule: string
  where: string
  why: string
}

/** What axe finds in `el`, rule by rule. */
export async function axeFindings(el: Element = document.body): Promise<AxeFinding[]> {
  const result = await axe.run(el, { rules: OFF, resultTypes: ['violations'] })
  return result.violations.map((v) => ({
    rule: v.id,
    impact: v.impact ?? null,
    help: v.help,
    nodes: v.nodes.map((n) => document.querySelector(String(n.target[0]))).filter((e): e is Element => !!e),
  }))
}

const named = (el: Element) => el.outerHTML.slice(0, 160)

/** Fails on anything axe finds in `el` that `known` doesn't excuse — and on a known finding no
 *  longer found, so the list can only shrink. */
export async function expectNoAxe(el: Element = document.body, known: readonly KnownFinding[] = []) {
  const found = await axeFindings(el)
  const excused = new Set<KnownFinding>()
  const unexcused: string[] = []
  for (const f of found) {
    for (const node of f.nodes) {
      const by = known.find((k) => k.rule === f.rule && node.matches(k.where))
      if (by) excused.add(by)
      else unexcused.push(`${f.rule} (${f.impact}): ${f.help}\n    ${named(node)}`)
    }
  }
  expect(unexcused, `axe found:\n${unexcused.join('\n')}`).toEqual([])
  const gone = known.filter((k) => !excused.has(k)).map((k) => `${k.rule} on ${k.where}`)
  expect(gone, `no longer found, so off the known list: ${gone.join(', ')}`).toEqual([])
}
