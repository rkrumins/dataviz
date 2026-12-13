/**
 * The richer assistant: counts as a chart (with its table), an impact lit on the canvas and
 * watched for changes, a question taken off screen to be asked again, and another tab's news —
 * a conversation deleted there leaves this tab too.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { queryClient } from '@/lib/queryClient'
import { registerCanvasActions, type CanvasActions } from '@/store/canvasActionsBridge'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'

import type { ChartData, ImpactData } from '../api/types'
import { ChartBlock } from '../components/blocks/ChartBlock'
import { ImpactReportCard } from '../components/blocks/ImpactReportCard'
import '../lib/chatController'
import { useAssistantStore } from '../store/assistantStore'

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const realFetch = globalThis.fetch
let watches: unknown[] = []
const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.endsWith('/api/v1/ai/status')) return json({ configured: true, personas: { data: true, help: true } })
    if (url.includes('/api/v1/ai/watches') && init?.method === 'POST' && !url.includes('/check')) {
        const made = { id: 'w1', ...JSON.parse(String(init.body)), changed: false, lastCheckedAt: 'now' }
        watches = [made]
        return json(made, 201)
    }
    if (url.includes('/api/v1/ai/watches')) return json({ items: watches })
    return json({}, 404)
})

const unregister: Array<() => void> = []
beforeEach(() => {
    queryClient.clear()
    watches = []
    globalThis.fetch = fetchMock as unknown as typeof fetch
    fetchMock.mockClear()
    useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, aiAssistantEnabled: true } })
})
afterEach(() => {
    globalThis.fetch = realFetch
    unregister.splice(0).forEach((fn) => fn())
})

const e = (urn: string, name: string, type = 'schemaField') => ({ urn, name, type })

const CHART: ChartData = {
    title: 'PII columns by table', groupBy: 'container',
    series: [{ key: 'urn:a', label: 'customers', count: 12 }, { key: 'urn:b', label: 'orders', count: 30 }],
    other: 8, total: 50, totalExact: true, viewId: 'v1',
    query: { predicate: { kind: 'tag', op: 'has', values: ['pii'] }, scopeMode: 'view' },
}

const IMPACT: ImpactData = {
    direction: 'downstream', target: e('urn:first_name', 'first_name'), change: null, severity: 'medium',
    summary: 'first_name reaches one dashboard.', totals: { entities: 3, exact: true },
    consumers: [{ ...e('urn:dash', 'Customer 360', 'dashboard'), hops: 2 }],
    paths: [{ nodes: [e('urn:first_name', 'first_name'), e('urn:full_name', 'full_name'), e('urn:dash', 'Customer 360', 'dashboard')],
        edges: [{ type: 'TRANSFORMS' }, { type: 'CONSUMES' }] }],
    viewId: 'v1',
}

const canvas = (): CanvasActions => ({
    viewId: 'v1', highlight: vi.fn(), clearHighlight: vi.fn(), reveal: vi.fn(), locateMany: vi.fn(),
    startTrace: vi.fn(), runSearch: vi.fn(), openCypher: vi.fn(), getContext: () => ({ viewId: 'v1', selectedUrns: [] }),
})

describe('a chart answer', () => {
    it('ranks the groups, keeps the rest as one neutral bar, and is a table a click away', () => {
        render(<MemoryRouter><ChartBlock data={CHART} /></MemoryRouter>)
        const list = screen.getByRole('list', { name: /PII columns by table, by where they are/ })
        const bars = within(list).getAllByRole('listitem')
        expect(bars.map((b) => b.getAttribute('aria-label'))).toEqual([
            'orders: 30, 60.0% of all', 'customers: 12, 24.0% of all', 'Everything else: 8, 16.0% of all',
        ])
        fireEvent.click(screen.getByRole('button', { name: 'Table' }))
        const table = screen.getByRole('table')
        expect(within(table).getByRole('columnheader', { name: 'Share' })).toBeInTheDocument()
        expect(within(table).getByRole('rowheader', { name: 'orders' })).toBeInTheDocument()
    })
})

describe('an impact on the canvas', () => {
    it('lights the entity, its paths and where they end, together, on the view’s canvas', () => {
        const c = canvas()
        unregister.push(registerCanvasActions(c))
        render(<MemoryRouter><ImpactReportCard data={IMPACT} /></MemoryRouter>)
        fireEvent.click(screen.getByRole('button', { name: 'Highlight on canvas' }))
        expect(c.highlight).toHaveBeenCalledWith(['urn:first_name', 'urn:full_name', 'urn:dash'], { label: 'what depends on first_name' })
    })

    it('is watched: the service remembers it, and the button says so', async () => {
        render(<MemoryRouter><ImpactReportCard data={IMPACT} /></MemoryRouter>)
        fireEvent.click(await screen.findByRole('button', { name: 'Watch' }))
        await screen.findByRole('button', { name: 'Watching' })
        const made = fetchMock.mock.calls.find(([u, i]) => String(u).includes('/ai/watches?viewId=v1') && i?.method === 'POST')!
        expect(JSON.parse(String(made[1]!.body))).toEqual({ viewId: 'v1', urn: 'urn:first_name', name: 'first_name', direction: 'downstream' })
        expect(screen.getByRole('button', { name: 'Watching' })).toHaveAttribute('aria-pressed', 'true')
    })
})

describe('the conversation on screen', () => {
    const initial = useAssistantStore.getState()
    afterEach(() => useAssistantStore.setState(initial, true))

    it('takes a question and what followed it off screen, and adopts the question’s stored id', () => {
        const s = useAssistantStore.getState()
        s.appendTurns({ role: 'user', id: 'q1', text: 'One' }, { role: 'user', id: 'q2', text: 'Two' })
        s.adoptUserMessageId('q2', 'msg_2')
        expect(useAssistantStore.getState().turns[1]).toMatchObject({ id: 'q2', messageId: 'msg_2' })
        useAssistantStore.getState().truncateFrom('q2')
        expect(useAssistantStore.getState().turns.map((t) => t.id)).toEqual(['q1'])
    })

    it('leaves a conversation deleted in another tab', async () => {
        useAssistantStore.setState({ conversationId: 'conv_9', turns: [{ role: 'user', id: 'q', text: 'Hi' }] })
        const otherTab = new BroadcastChannel('ai-assistant')
        otherTab.postMessage({ type: 'conversation-deleted', conversationId: 'conv_9' })
        await waitFor(() => expect(useAssistantStore.getState().conversationId).toBeNull())
        expect(useAssistantStore.getState().turns).toEqual([])
        otherTab.close()
    })
})
