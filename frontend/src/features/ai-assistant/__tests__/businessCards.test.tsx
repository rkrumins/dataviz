/**
 * The business answers' cards: what a view is (its flow, what it begins with and produces, how
 * complete it is), whether to trust a thing (each signal in words with its evidence), how a thing
 * is calculated (formula, definition, each step's logic), and where to find something (what is
 * ready to use first, each with why it matched). Their buttons act on the canvas when it is
 * showing that view.
 */
import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AI_FIXTURES } from '@/harness/aiFixtures'
import { registerCanvasActions, type CanvasActions } from '@/store/canvasActionsBridge'

import type { Block, DerivationData, OverviewData, ProfileData, ResultsData } from '../api/types'
import { BlockView } from '../components/BlockView'
import { answerAsText, emptyAssistantTurn } from '../lib/transcript'

/** The card a harness fixture streams. */
function blockOf(fixture: string): Block {
    const frame = AI_FIXTURES[fixture].frames!.find((f) => (f as { event: string }).event === 'block')
    return (frame as { data: Block }).data
}
const OVERVIEW = blockOf('overview') as Extract<Block, { type: 'overview' }>
const PROFILE = blockOf('profile') as Extract<Block, { type: 'profile' }>
const DERIVATION = blockOf('derivation') as Extract<Block, { type: 'derivation' }>
const FIND = blockOf('find') as Extract<Block, { type: 'results' }>

function show(block: Block) {
    return render(
        <MemoryRouter>
            <BlockView block={block} anchorPrefix="t" onClarify={vi.fn()} onOther={vi.fn()} onAsk={vi.fn()} busy={false} />
        </MemoryRouter>,
    )
}

const unregister: Array<() => void> = []
afterEach(() => { while (unregister.length) unregister.pop()!() })

function canvasOn(viewId: string): CanvasActions {
    const canvas: CanvasActions = {
        viewId, highlight: vi.fn(), clearHighlight: vi.fn(), reveal: vi.fn(), locateMany: vi.fn(),
        startTrace: vi.fn(), runSearch: vi.fn(), openCypher: vi.fn(),
        getContext: () => ({ viewId, selectedUrns: [] }),
    }
    unregister.push(registerCanvasActions(canvas))
    return canvas
}

describe('ViewOverviewCard', () => {
    it('says what the view is, how things flow through it, and what it produces', () => {
        show(OVERVIEW)
        const card = screen.getByRole('region', { name: 'Supply chain' })
        expect(within(card).getByText(/Where shipments, suppliers and stock levels come from/)).toBeInTheDocument()
        expect(within(card).getByRole('list', { name: /^How things flow: Jobs \(41\), then Tables \(184\) and Columns \(1420\), then/ }))
            .toBeInTheDocument()
        expect(within(card).getByText('What it produces')).toBeInTheDocument()
        expect(within(card).getByRole('button', { name: /Monday ops review/ })).toBeInTheDocument()
    })

    it('shows how complete it is in words, not colour alone, and its gaps', () => {
        show(OVERVIEW)
        const described = screen.getByText('Have a description').closest('li')!
        expect(described).toHaveTextContent('1,418 of 1,773 (80%)')
        expect(screen.getByText('Are checked').closest('li')).toHaveTextContent('204 checks')
        expect(screen.getByText('62 tables have no checks.')).toBeInTheDocument()
    })

    it('says "at least" for a count a very large graph cut short', () => {
        const coverage = OVERVIEW.data.coverage.map((c) => c.key === 'described' ? { ...c, atLeast: true } : c)
        show({ ...OVERVIEW, data: { ...OVERVIEW.data, coverage } })
        expect(screen.getByText('Have a description').closest('li')).toHaveTextContent('at least 1,418 of 1,773')
        expect(screen.getByText('Are checked').closest('li')).not.toHaveTextContent('at least')
    })

    it('with no flow, shows how it is organised instead', () => {
        const data: OverviewData = { ...OVERVIEW.data, stages: [], starts: null, ends: null, hierarchy: [['container', 'dataset']] }
        show({ ...OVERVIEW, data })
        expect(screen.getByText('How it is organised')).toBeInTheDocument()
        expect(screen.queryByText('What it produces')).not.toBeInTheDocument()
        expect(screen.queryByRole('button', { name: /what it produces/i })).not.toBeInTheDocument()
    })

    it('highlights what the view produces on its canvas', () => {
        const canvas = canvasOn(OVERVIEW.data.viewId!)
        show(OVERVIEW)
        fireEvent.click(screen.getByRole('button', { name: 'Highlight what it produces' }))
        expect(canvas.highlight).toHaveBeenCalledWith(
            OVERVIEW.data.ends!.items.map((e) => e.urn), { label: 'what this view produces' })
    })
})

describe('AssetProfileCard', () => {
    it('says whether to trust it, signal by signal, each in words with its evidence', () => {
        show(PROFILE)
        const signals = screen.getByText('Can it be trusted').parentElement!.nextElementSibling as HTMLElement
        const owned = within(signals).getByText('Owned').closest('li')!
        expect(owned).toHaveTextContent('OwnedYesOps analytics')
        expect(within(signals).getByText('Business definition').closest('li')).toHaveTextContent('Partly')
        expect(within(signals).getByText('Certified').closest('li')).toHaveTextContent('NoNot tagged certified or critical.')
        expect(screen.queryByText('Certified', { selector: 'header span' })).not.toBeInTheDocument()
    })

    it('shows what it means, who owns it, where it comes from and what uses it, its checks and timing', () => {
        show(PROFILE)
        expect(screen.getByText('A leg delivered no later than its promised date.')).toBeInTheDocument()
        expect(screen.getByText('Defined by, on what it holds')).toBeInTheDocument()
        expect(screen.getByText('Where it comes from')).toBeInTheDocument()
        expect(screen.getByText('38 in all')).toBeInTheDocument()
        expect(screen.getByText('not_null · severity error')).toBeInTheDocument()
        expect(screen.getByText('and 2 more on what feeds it')).toBeInTheDocument()
        expect(screen.getByText('Every hour')).toBeInTheDocument()
        expect(screen.getByText('Not certified.')).toBeInTheDocument()
    })

    it('folds the properties that are not business facts', () => {
        show(PROFILE)
        expect(screen.getByText('rowCount')).toBeInTheDocument()
        expect(screen.queryByText('materialization')).not.toBeInTheDocument()
        fireEvent.click(screen.getByRole('button', { name: 'All 4 details' }))
        expect(screen.getByText('materialization')).toBeInTheDocument()
    })

    it('shows a definition and a domain its properties record, by the names its semantic layer gives them', () => {
        const data: ProfileData = {
            ...PROFILE.data,
            definitions: [{ key: 'f_def', label: 'Business definition', value: 'Revenue after refunds, recognised when earned.' }],
            belongsToValues: [{ key: 'f_org', label: 'Business domain', value: 'Finance', on: 'revenue_summary' }],
            facts: [{ key: 'f_expr', label: 'Formula', value: 'SUM(amount) - SUM(refund)', role: 'logic' }],
        }
        show({ ...PROFILE, data })
        expect(screen.getByText('Revenue after refunds, recognised when earned.').previousElementSibling)
            .toHaveTextContent('Business definition')
        const domain = screen.getByText('Finance')
        expect(domain.closest('span')).toHaveTextContent('Finance · Business domain, on revenue_summary')
        expect(screen.getByText('Formula')).toBeInTheDocument()
        expect(screen.queryByText('f_expr')).not.toBeInTheDocument()
    })

    it('says certified in the header when it is, and opens its trace on the canvas', () => {
        const data: ProfileData = { ...PROFILE.data, signals: [{ key: 'certified', label: 'Certified', state: 'yes', evidence: 'tagged certified' }] }
        const canvas = canvasOn(PROFILE.data.viewId!)
        show({ ...PROFILE, data })
        expect(screen.getAllByText('Certified')[0].closest('header')).not.toBeNull()
        fireEvent.click(screen.getByRole('button', { name: 'Open the trace' }))
        expect(canvas.startTrace).toHaveBeenCalledWith([PROFILE.data.target.urn], { direction: 'downstream', depth: 6 })
    })
})

describe('DerivationCard', () => {
    it('shows the recorded calculation, its definition, and each step with its logic', () => {
        show(DERIVATION)
        expect(screen.getByRole('region', { name: 'How on_time_rate is calculated' })).toBeInTheDocument()
        expect(screen.getByText('AVG(CASE WHEN delivered_at <= promised_at THEN 1 ELSE 0 END)')).toBeInTheDocument()
        expect(screen.getByText('On-time delivery')).toBeInTheDocument()
        const path = screen.getByRole('list', { name: 'Path 1, from its source' })
        expect(within(path).getByText("MAX(event_ts) FILTER (WHERE status = 'DELIVERED')")).toBeInTheDocument()
        expect(within(path).getByText('aggregate by leg_id')).toBeInTheDocument()
    })

    it('says when nothing records how it is calculated, and what shows it when it has no flow', () => {
        const data: DerivationData = {
            ...DERIVATION.data, formula: [], hasLogic: false, shownOn: { urn: 'urn:dash:ops', name: 'Monday ops review', type: 'dashboard' },
            notes: ['No calculation is recorded on on_time_rate or on what it is built from; this shows what it is built from.'],
        }
        show({ ...DERIVATION, data })
        expect(screen.getByText('How Monday ops review is built')).toBeInTheDocument()
        expect(screen.getByText(/No calculation is recorded/)).toBeInTheDocument()
    })

    it('highlights the path and opens the trace upstream on the canvas', () => {
        const canvas = canvasOn(DERIVATION.data.viewId!)
        show(DERIVATION)
        fireEvent.click(screen.getByRole('button', { name: 'Highlight the path' }))
        expect(canvas.highlight).toHaveBeenCalledWith(['urn:col:event_ts', 'urn:col:delivered_at', 'urn:col:on_time_rate'],
            { label: 'how on_time_rate is calculated' })
        fireEvent.click(screen.getByRole('button', { name: 'Open the trace' }))
        expect(canvas.startTrace).toHaveBeenCalledWith(['urn:col:on_time_rate'], { direction: 'upstream', depth: 10 })
    })
})

describe('results found by meaning', () => {
    it('lists what is ready to use first, then what else matched, each with why', () => {
        show(FIND)
        const ready = screen.getByText('Ready to use').parentElement!.nextElementSibling as HTMLElement
        expect(within(ready).getByText('Supplier scorecard')).toBeInTheDocument()
        expect(within(ready).getByText('Name matches “supplier”')).toBeInTheDocument()
        expect(within(ready).getByText('Certified')).toBeInTheDocument()
        const also = screen.getByText('Also matches').parentElement!.nextElementSibling as HTMLElement
        expect(within(also).getByText('fct_supplier_otd')).toBeInTheDocument()
        expect(within(also).queryByText('Supplier scorecard')).not.toBeInTheDocument()
    })

    it('a plain search still lists its matches as chips', () => {
        const data: ResultsData = { ...FIND.data, groups: null, items: FIND.data.items.map(({ why: _why, group: _group, ...e }) => e) }
        show({ ...FIND, data })
        expect(screen.queryByText('Ready to use')).not.toBeInTheDocument()
        expect(screen.getByText('First 5')).toBeInTheDocument()
    })
})

describe('copying a business answer', () => {
    it('copies the flow, the trust signals, the formula, and why each match matched', () => {
        const turn = { ...emptyAssistantTurn(), text: 'Here.', blocks: [OVERVIEW, PROFILE, DERIVATION, FIND] }
        const text = answerAsText(turn)
        expect(text).toContain('1. Jobs')
        expect(text).toContain('Produces: Monday ops review, Supplier scorecard, Stock cover')
        expect(text).toContain('- Have a description: 1418 of 1773')
        expect(text).toContain('- Owned: yes — Ops analytics')
        expect(text).toContain('- aggregationLogic: AVG(CASE WHEN delivered_at <= promised_at THEN 1 ELSE 0 END)')
        expect(text).toContain('- Supplier scorecard (dashboard) — Name matches “supplier”')
    })
})
