/**
 * Display rules on the board (R4.1): the view's rules paint the cards they match — a tint and a
 * frame, in the rule's colours — and name themselves on them (chips in the facts line, dots where
 * the density has no room for one), and paint the lines whose relationships they match. A draft's
 * change outranks a rule's look; a trace's lines take none. A rule's answer re-renders only the
 * cards whose look it changed, and a table's card reads its rows' looks through one selector. The
 * engine also counts each rule in the view, which the Property Manager shows.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { useDisplayRuleMatchStore, type DisplayRuleTag } from '@/store/displayRuleMatchStore'
import { usePreferencesStore } from '@/store/preferences'
import { useSearchStore } from '@/store/searchStore'
import { stageNodeEdit } from '@/features/versioning/model/stageNodeEdit'
import type { DisplayRuleConfig } from '@/types/schema'
import { lineStrokeWidth } from '../../context-view/lineWeight'
import { dashArrayOf } from '../../ruleLines'
import { RuleLookMemory } from '../lines/ruleLooks'
import type { BoardLine } from '../model/lines'
import { chevronOf, mount, nodeEl, press, resetBoard, settled, type BoardRules } from './boardEditKit'

/** How often each card read its rules' look (once a render), and how often a table's card read its
 *  rows' looks. */
const reads = vi.hoisted(() => ({ cards: new Map<string, number>(), rows: 0 }))
vi.mock('../nodes/useRuleLook', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../nodes/useRuleLook')>()
  return {
    ...actual,
    useRuleLook: (id: string, marked: boolean) => {
      reads.cards.set(id, (reads.cards.get(id) ?? 0) + 1)
      return actual.useRuleLook(id, marked)
    },
    useRowRuleLooks: (rowIds: readonly string[]) => {
      reads.rows += 1
      return actual.useRowRuleLooks(rowIds)
    },
  }
})

const rule = (id: string, name: string, color: string, more: Partial<DisplayRuleConfig>): DisplayRuleConfig => ({
  id, name, color, enabled: true, createdAt: `2026-01-0${id.length % 9}T00:00:00Z`,
  predicate: { kind: 'group', op: 'and', children: [] }, ...more,
})
const LIBRARY: DisplayRuleConfig[] = [
  rule('gold', 'Gold tier', '#d97706', { style: { fill: true } }),
  rule('review', 'Needs review', '#e11d48', { style: { frame: 'dashed' } }),
  rule('critical', 'Critical feed', '#7c3aed', { target: 'relationships', style: { dash: 'dashed', width: 3 } }),
]
/** A flow between two of the top level, loaded as itself (not rolled up). */
const FLOW = { id: 'e:d0>d1', source: 'd:0', target: 'd:1', data: { edgeType: 'FLOWS_TO' } } as LineageEdge
/** A small estate, so a table's card is six levels down: one of each, two tables of three columns. */
const SMALL = { systems: 2, applications: 1, containers: 1, nested: 1, tables: 2, columns: 3, hugeEvery: 1_000_000 }
const TABLE = 'd:0/s:0/a:0/c:0/n:0/t:0'
const COLUMN = `${TABLE}/col:1`
const RULES: BoardRules = {
  library: LIBRARY,
  entities: { gold: ['d:0', 'd:0/s:1', COLUMN], review: ['d:1', 'd:0/s:1', `${TABLE}/col:2`] },
  edges: { critical: [FLOW.id] },
}

/** An entity's own element on the board: its card, its island or its section. */
const viewOf = (id: string) => nodeEl(id)?.querySelector<HTMLElement>(`[data-entity-id="${CSS.escape(id)}"]`) ?? null
const rowOf = (id: string) => document.querySelector<HTMLElement>(`[data-row-id="${CSS.escape(id)}"]`)
const painted = (id: string) => viewOf(id)?.hasAttribute('data-gx-rule-fill') ?? false

/** Open each container down to `urn`, from the top. */
async function openDown(urn: string) {
  const parts = urn.split('/')
  for (let i = 1; i <= parts.length; i++) {
    const id = parts.slice(0, i).join('/')
    await waitFor(() => expect(nodeEl(id)?.querySelector('.gx-chevron')).toBeTruthy(), { timeout: 8000 })
    await act(async () => { fireEvent.click(chevronOf(id)) })
    await settled()
  }
}

const density = usePreferencesStore.getState().canvasDensity
beforeEach(() => { vi.useRealTimers(); localStorage.clear(); reads.cards.clear(); reads.rows = 0 })
afterEach(() => {
  usePreferencesStore.setState({ canvasDensity: density })
  useSearchStore.setState({ matchUrnSet: new Set() } as never)
  resetBoard()
})

describe('display rules on the board', () => {
  it('paints a matched card: its tint and its frame, in the rules’ colours', async () => {
    await mount({ draft: false, rules: RULES })
    await waitFor(() => expect(painted('d:0')).toBe(true), { timeout: 8000 })
    expect(viewOf('d:0')!.style.getPropertyValue('--gx-rule-fill')).toBe('#d97706')
    await waitFor(() => expect(viewOf('d:1')!.getAttribute('data-gx-rule-frame')).toBe('dashed'))
    expect(viewOf('d:1')!.style.getPropertyValue('--gx-rule-frame')).toBe('#e11d48')
    expect(viewOf('d:1')!.querySelector('.gx-rule-frame')).not.toBeNull()
    // What no rule matches is drawn as it was.
    expect(painted('d:2')).toBe(false)
    expect(viewOf('d:2')!.hasAttribute('data-gx-rule-frame')).toBe(false)
    expect(viewOf('d:2')!.querySelector('.gx-rule-frame')).toBeNull()
  }, 20000)

  it('names the rules that tag a card: chips in its facts line — dots on its type line where there is no room for one', async () => {
    await mount({ draft: false, rules: RULES })
    await waitFor(() => expect(viewOf('d:0')!.querySelector('.gx-facts')?.textContent).toContain('Gold tier'), { timeout: 8000 })
    await act(async () => { usePreferencesStore.setState({ canvasDensity: 'minimal' }) })
    await waitFor(() => expect(viewOf('d:0')!.querySelector('.gx-facts')).toBeNull())
    expect(within(viewOf('d:0')!.querySelector<HTMLElement>('.gx-meta')!).getByRole('img', { name: 'Gold tier' })).toBeInTheDocument()
  }, 20000)

  it('a change outranks a rule: an edited card wears its change, not the rule’s tint — and keeps its chips', async () => {
    await mount({ draft: true, rules: RULES })
    await waitFor(() => expect(painted('d:0')).toBe(true), { timeout: 8000 })
    const node = useCanvasStore.getState().nodes.find((n) => n.id === 'd:0')!
    await act(async () => { stageNodeEdit('d:0', node.data, { ...node.data, label: 'Finance, renamed' }) })
    await waitFor(() => expect(viewOf('d:0')!.getAttribute('data-gx-change')).toBe('modified:staged'))
    expect(painted('d:0')).toBe(false)
    expect(viewOf('d:0')!.textContent).toContain('Gold tier')
  }, 20000)

  it('paints a line for a relationship a rule matches: its colour, width and dash, read at rest', async () => {
    await mount({ draft: false, rules: RULES, edges: [FLOW] })
    await waitFor(() => expect(document.querySelector('[data-line-rule]')).not.toBeNull(), { timeout: 8000 })
    const line = document.querySelector('[data-line-rule]')!
    expect(line.getAttribute('data-line-rule')).toBe('#7c3aed')
    const path = line.querySelector('path')!
    const width = Number(path.getAttribute('stroke-width'))
    expect(path.getAttribute('stroke')).toBe('#7c3aed')
    // The rule's width, scaled at rest as every line is (and as on the Context View).
    expect(width).toBe(lineStrokeWidth(3, 'idle', usePreferencesStore.getState().lineWeight))
    expect(path.getAttribute('stroke-dasharray')).toBe(dashArrayOf('dashed', width))
    expect(Number(path.getAttribute('stroke-opacity'))).toBeGreaterThanOrEqual(0.85)
    // Only that line: the others are drawn as before.
    expect(document.querySelectorAll('[data-line-rule]')).toHaveLength(1)
  }, 20000)

  it('in a trace the lines take no rule’s look; the cards keep theirs', async () => {
    await mount({ draft: false, rules: RULES, edges: [FLOW] })
    await waitFor(() => expect(document.querySelector('[data-line-rule]')).not.toBeNull(), { timeout: 8000 })
    // Open d:0, so its systems are loaded and answered (a trace draws in Flow, where an open
    // container gives way to its children: d:0 itself has no card there).
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await settled()
    await waitFor(() => expect(painted('d:0/s:1')).toBe(true), { timeout: 8000 })
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('t')
    await waitFor(() => expect(nodeEl('d:0/s:1')?.querySelector('[data-trace-role]')).toBeTruthy(), { timeout: 8000 })
    expect(document.querySelector('[data-line-rule]')).toBeNull()
    expect(painted('d:0/s:1')).toBe(true)
    expect(viewOf('d:0/s:1')!.getAttribute('data-gx-rule-frame')).toBe('dashed')
    await press('Escape')
    await waitFor(() => expect(document.querySelector('[data-line-rule]')).not.toBeNull())
  }, 30000)

  it('a rule’s answer re-renders only the cards whose look it changed', async () => {
    await mount({ draft: false, rules: RULES })
    await waitFor(() => expect(viewOf('d:1')?.getAttribute('data-gx-rule-frame')).toBe('dashed'), { timeout: 8000 })
    await waitFor(() => expect(painted('d:0')).toBe(true))
    await settled()
    reads.cards.clear()
    await act(async () => { useDisplayRuleMatchStore.getState().applyMembership(['gold'], ['d:2'], { gold: ['d:2'] }) })
    await waitFor(() => expect(painted('d:2')).toBe(true))
    expect([...reads.cards.keys()]).toEqual(['d:2'])
  }, 20000)

  it('a table’s columns: one read of the rules for all of them, and a tint that leaves a row’s selection and search mark', async () => {
    await mount({ draft: false, rules: RULES, more: SMALL })
    await openDown(TABLE)
    await waitFor(() => expect(rowOf(COLUMN)?.hasAttribute('data-gx-rule-fill')).toBe(true), { timeout: 8000 })
    expect(rowOf(COLUMN)!.style.getPropertyValue('--gx-rule-fill')).toBe('#d97706')
    expect(rowOf(`${TABLE}/col:2`)!.getAttribute('data-gx-rule-frame')).toBe('dashed')
    expect(within(rowOf(COLUMN)!).getByRole('img', { name: 'Gold tier' })).toBeInTheDocument()
    expect(rowOf(`${TABLE}/col:0`)!.hasAttribute('data-gx-rule-fill')).toBe(false)
    // No row reads the rules itself: its card does, once a render.
    expect([...reads.cards.keys()].filter((id) => id.startsWith(`${TABLE}/`))).toEqual([])
    expect(reads.rows).toBeGreaterThan(0)
    // Selected and matched by a search, the row keeps both — and its tint.
    await act(async () => {
      useCanvasStore.getState().selectNode(COLUMN)
      useSearchStore.setState({ matchUrnSet: new Set([COLUMN]) } as never)
    })
    await waitFor(() => expect(rowOf(COLUMN)!.classList.contains('gx-match')).toBe(true))
    expect(rowOf(COLUMN)!.className).toContain('bg-accent-lineage/10')
    expect(rowOf(COLUMN)!.hasAttribute('data-gx-rule-fill')).toBe(true)
  }, 40000)

  it('counts each rule in the view, so the Property Manager’s counts resolve', async () => {
    await mount({ draft: false, rules: RULES })
    await waitFor(() => expect(useDisplayRuleMatchStore.getState().countsByRule.get('gold')).toMatchObject({ count: 3, complete: true }), { timeout: 8000 })
    expect(useDisplayRuleMatchStore.getState().countsByRule.get('critical')).toMatchObject({ count: 1, complete: true })
  }, 20000)
})

describe('RuleLookMemory', () => {
  const critical: DisplayRuleTag = { id: 'critical', name: 'Critical feed', color: '#7c3aed', target: 'relationships', style: { width: 3 } }
  const line = (id: string, members: string[]): BoardLine => ({
    id, source: { node: 'a', slot: '' }, target: { node: 'b', slot: '' }, sourceEntity: 'a', targetEntity: 'b',
    weight: members.length, types: ['FLOWS_TO'], rollup: false, partial: false, kind: 'lineage',
    members: members.map((m) => ({ id: m, source: 'a', target: 'b', data: { edgeType: 'FLOWS_TO' } }) as LineageEdge),
  })

  it('paints a line for its matched members, and keeps an unchanged look’s object', () => {
    const memory = new RuleLookMemory()
    const matches = new Map([['critical', new Set(['e1'])]])
    const first = memory.looks([critical], matches, [line('l1', ['e1']), line('l2', ['e2'])])
    expect([...first.keys()]).toEqual(['l1'])
    expect(first.get('l1')).toMatchObject({ color: '#7c3aed', width: 3, chips: [critical] })
    // The board changed (a new line); l1's look did not: the same object.
    const second = memory.looks([critical], matches, [line('l1', ['e1']), line('l3', ['e1'])])
    expect(second.get('l1')).toBe(first.get('l1'))
    expect(second.get('l3')).toBeDefined()
  })

  it('paints nothing when no rule styling relationships matches anything', () => {
    const memory = new RuleLookMemory()
    expect(memory.looks([critical], new Map(), [line('l1', ['e1'])]).size).toBe(0)
  })
})
