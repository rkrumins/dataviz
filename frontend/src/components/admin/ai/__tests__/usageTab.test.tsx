/**
 * The Usage tab's account of how answers went: how soon they started and
 * finished, how many failed or were stopped, how much the prompt cache
 * served, and which connection answered — the fallback showing up there.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { UsageReport } from '@/services/aiAdminService'
import { UsageTab } from '../usage/UsageTab'

const { svc } = vi.hoisted(() => ({ svc: { usage: vi.fn() } }))
vi.mock('@/services/aiAdminService', async (importOriginal) => {
    const actual = await importOriginal<typeof import('@/services/aiAdminService')>()
    return { ...actual, aiAdminService: svc }
})

const REPORT: UsageReport = {
    days: [
        { day: '2026-12-11', requests: 40, inputTokens: 90_000, outputTokens: 9_000, cachedInputTokens: 30_000 },
        { day: '2026-12-12', requests: 60, inputTokens: 110_000, outputTokens: 11_000, cachedInputTokens: 50_000 },
    ],
    performance: {
        answers: 100,
        firstWordMs: { p50: 850, p95: 3_400 },
        totalMs: { p50: 6_200, p95: 21_000 },
        errorRate: 0.031, stoppedRate: 0.02,
        byConnection: [{ name: 'Corp gateway', answers: 94 }, { name: 'Backup gateway', answers: 6 }],
        cachedInputShare: 0.4,
    },
    feedbackByDay: [{ day: '2026-12-12', up: 5, down: 2 }],
    feedback: { up: 5, down: 2 },
    recentDown: [],
}

const renderTab = () => render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <UsageTab />
    </QueryClientProvider>,
)

describe('the Usage tab', () => {
    beforeEach(() => vi.clearAllMocks())

    it('says how soon answers started and finished, how many failed, and what the cache served', async () => {
        svc.usage.mockResolvedValue(REPORT)
        renderTab()
        const figures = await screen.findByText('First words')
        const list = figures.closest('dl') as HTMLElement
        expect(within(list).getByText('850 ms')).toBeInTheDocument()
        expect(within(list).getByText('typical · 3.4 s for the slowest 1 in 20')).toBeInTheDocument()
        expect(within(list).getByText('6.2 s')).toBeInTheDocument()
        expect(within(list).getByText('typical · 21 s for the slowest 1 in 20')).toBeInTheDocument()
        expect(within(list).getByText('3.1%')).toBeInTheDocument()
        expect(within(list).getByText('40%')).toBeInTheDocument()
    })

    it('names each connection that answered, the fallback included', async () => {
        svc.usage.mockResolvedValue(REPORT)
        renderTab()
        expect(await screen.findByText(/Answered by/)).toHaveTextContent('100 answers')
        expect(screen.getAllByText('Backup gateway').length).toBeGreaterThan(0)
    })

    it('charts unhelpful answers per day, with a table of both ratings', async () => {
        svc.usage.mockResolvedValue(REPORT)
        renderTab()
        expect(await screen.findByText('Answers marked unhelpful per day')).toBeInTheDocument()
    })

    it('says so when nothing was answered', async () => {
        svc.usage.mockResolvedValue({
            ...REPORT, days: [], feedbackByDay: [], feedback: { up: 0, down: 0 },
            performance: { ...REPORT.performance, answers: 0, byConnection: [] },
        })
        renderTab()
        expect(await screen.findByText('No answers in the last 30 days')).toBeInTheDocument()
        expect(screen.queryByText('Answers marked unhelpful per day')).not.toBeInTheDocument()
    })
})
