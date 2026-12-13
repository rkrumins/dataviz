/**
 * An answer that outlives a dropped connection: followed again from the last event it delivered,
 * stopped on the server when the person presses Stop, and picked up when its conversation opens.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { aiService } from '../api/aiService'
import type { Conversation } from '../api/types'
import { openConversation, sendMessage, stopStreaming } from '../lib/chatController'
import type { SseFrame } from '../lib/sseStream'
import type { AssistantTurn } from '../lib/transcript'
import { useAssistantStore } from '../store/assistantStore'

vi.mock('../api/aiService', async (importOriginal) => {
    const real = await importOriginal<typeof import('../api/aiService')>()
    return {
        ...real,
        aiService: {
            streamChat: vi.fn(),
            followTurn: vi.fn(),
            cancelTurn: vi.fn(async () => {}),
            getConversation: vi.fn(),
        },
    }
})

type Opts = { onFrame: (frame: SseFrame) => void; signal?: AbortSignal }
const frame = (event: string, data: unknown, id?: number): SseFrame =>
    ({ event, data: JSON.stringify(data), ...(id !== undefined ? { id: String(id) } : {}) })
const META = frame('meta', { conversationId: 'conv_1', messageId: 'msg_1', turnId: 'msg_1', persona: 'data' }, 1)

const streamChat = vi.mocked(aiService.streamChat)
const followTurn = vi.mocked(aiService.followTurn)
const cancelTurn = vi.mocked(aiService.cancelTurn)
const getConversation = vi.mocked(aiService.getConversation)

const answer = () => useAssistantStore.getState().turns.find((t): t is AssistantTurn => t.role === 'assistant')!
const ask = () => sendMessage({ message: 'Which tables hold PII?', persona: 'data', context: {} })

/** A stream that stays open until its signal aborts. */
const hold = (opts: Opts) => new Promise<void>((_, reject) => {
    opts.signal?.addEventListener('abort', () => reject(new DOMException('stopped', 'AbortError')))
})

beforeEach(() => {
    vi.clearAllMocks()
    useAssistantStore.setState({ turns: [], conversationId: null, open: true, unread: false })
})
afterEach(() => { vi.useRealTimers() })

describe('a dropped connection', () => {
    it('is followed again from the last event it delivered, and the answer finishes', async () => {
        vi.useFakeTimers()
        streamChat.mockImplementation(async (_req, opts) => {
            opts.onFrame(META)
            opts.onFrame(frame('text', { delta: 'There are ' }, 2))
            // …and the connection drops: no `done`.
        })
        followTurn.mockImplementation(async (_turnId, _after, opts) => {
            opts.onFrame(frame('text', { delta: '312.' }, 3))
            opts.onFrame(frame('done', { status: 'ok' }, 4))
        })
        const sent = ask()
        await vi.advanceTimersByTimeAsync(0)
        expect(answer().reconnecting).toBe(true)
        await vi.advanceTimersByTimeAsync(1_000)
        await sent
        expect(followTurn).toHaveBeenCalledWith('msg_1', '2', expect.anything())
        expect(answer()).toMatchObject({ text: 'There are 312.', status: 'ok', finished: true, reconnecting: false })
    })

    it('keeps trying while the service is away, then gives up without progress', async () => {
        vi.useFakeTimers()
        streamChat.mockImplementation(async (_req, opts) => { opts.onFrame(META) })
        followTurn.mockRejectedValue(Object.assign(new Error('unreachable'), { status: 503 }))
        const sent = ask()
        await vi.advanceTimersByTimeAsync(70_000)
        await sent
        expect(followTurn.mock.calls.length).toBeGreaterThan(3)
        expect(answer()).toMatchObject({ status: 'error', error: { code: 'interrupted' }, reconnecting: false })
    })

    it('ends as interrupted when the answer is no longer known', async () => {
        vi.useFakeTimers()
        streamChat.mockImplementation(async (_req, opts) => { opts.onFrame(META) })
        followTurn.mockRejectedValue(Object.assign(new Error('No such answer.'), { status: 404 }))
        const sent = ask()
        await vi.advanceTimersByTimeAsync(1_000)
        await sent
        expect(followTurn).toHaveBeenCalledTimes(1)
        expect(answer()).toMatchObject({ status: 'error', error: { code: 'interrupted' } })
    })

    it('is not retried when the question was refused, or never reached an answer', async () => {
        streamChat.mockRejectedValueOnce(Object.assign(new Error('No AI model is connected.'), {
            status: 409, detail: { code: 'not_configured' },
        }))
        await ask()
        expect(answer()).toMatchObject({ status: 'error', error: { code: 'not_configured' } })
        useAssistantStore.setState({ turns: [] })
        streamChat.mockRejectedValueOnce(new TypeError('Failed to fetch'))
        await ask()
        expect(answer()).toMatchObject({ status: 'error', error: { code: 'request_failed', message: 'Failed to fetch' } })
        expect(followTurn).not.toHaveBeenCalled()
    })
})

describe('Stop', () => {
    it('asks the server to stop the answer, and keeps what arrived', async () => {
        streamChat.mockImplementation(async (_req, opts) => {
            opts.onFrame(META)
            opts.onFrame(frame('text', { delta: 'So far' }, 2))
            await hold(opts)
        })
        const sent = ask()
        await vi.waitFor(() => expect(answer().text).toBe('So far'))
        stopStreaming()
        await sent
        expect(cancelTurn).toHaveBeenCalledWith('msg_1')
        expect(answer()).toMatchObject({ status: 'stopped', text: 'So far' })
        expect(followTurn).not.toHaveBeenCalled()
    })

    it('opening another conversation only stops listening', async () => {
        streamChat.mockImplementation(async (_req, opts) => { opts.onFrame(META); await hold(opts) })
        getConversation.mockResolvedValue({ id: 'conv_2', title: 'Other', persona: 'data', messages: [] })
        const sent = ask()
        await vi.waitFor(() => expect(answer().messageId).toBe('msg_1'))
        await openConversation('conv_2')
        await sent
        expect(cancelTurn).not.toHaveBeenCalled()
    })
})

describe('a conversation whose answer is still being made', () => {
    it('shows the answer so far and follows it to its end', async () => {
        const stored: Conversation = {
            id: 'conv_1', title: 'PII', persona: 'data', runningTurnId: 'msg_9',
            messages: [{ id: 'msg_q', role: 'user', content: 'Which tables hold PII?' }],
        }
        getConversation.mockResolvedValue(stored)
        followTurn.mockImplementation(async (_turnId, _after, opts) => {
            opts.onFrame(frame('snapshot', { seq: 5, messageId: 'msg_9', text: 'There are 312', blocks: [], steps: [], status: 'ok' }, 5))
            opts.onFrame(frame('text', { delta: '.' }, 6))
            opts.onFrame(frame('done', { status: 'ok' }, 7))
        })
        await openConversation('conv_1')
        expect(followTurn).toHaveBeenCalledWith('msg_9', undefined, expect.anything())
        const turns = useAssistantStore.getState().turns
        expect(turns.map((t) => t.role)).toEqual(['user', 'assistant'])
        expect(answer()).toMatchObject({ id: 'msg_9', messageId: 'msg_9', text: 'There are 312.', status: 'ok', finished: true })
    })
})
