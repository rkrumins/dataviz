/**
 * AI service — the assistant's calls to `/api/v1/ai/*`.
 *
 * Everything but the chat is plain JSON through `authFetch` (session cookies, CSRF, a readable
 * error carrying `status` and the body's `detail`). The chat is a stream of server-sent events,
 * read by `postEventStream`. Every call is `silent403`: a person without the assistant's
 * permission, or a deployment with it switched off, is told so in the panel, not in the app-wide
 * access dialog.
 */
import { authFetch } from '@/services/apiClient'
import { getEventStream, postEventStream, type SseFrame } from '../lib/sseStream'
import type {
    AiStatus, ChatRequest, Concept, ContextBrief, ContextBriefParams, Conversation, ConversationSummary, DraftRequest,
    DraftResponse, ImpactWatch, SavedQuestion,
} from './types'

const API = '/api/v1/ai'

const QUIET = { silent403: true } as const

function json(method: string, body: unknown) {
    return { ...QUIET, method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
}

/** The service's own code for a refusal or failure (`not_configured`, `missing_permission`…). */
export function aiErrorCode(err: unknown): string | null {
    const detail = (err as { detail?: unknown } | null)?.detail
    if (detail && typeof detail === 'object') {
        const d = detail as { code?: unknown; error?: unknown; type?: unknown }
        for (const v of [d.code, d.error, d.type]) if (typeof v === 'string' && v) return v
    }
    return null
}

export const aiService = {
    getStatus(): Promise<AiStatus> {
        return authFetch<AiStatus>(`${API}/status`, QUIET)
    },

    /** What the assistant knows about a page — the "What I know" card. No model is asked. */
    getContext(params: ContextBriefParams): Promise<ContextBrief> {
        const qs = new URLSearchParams()
        for (const [k, v] of Object.entries(params)) if (v) qs.set(k, v)
        return authFetch<ContextBrief>(`${API}/context?${qs}`, QUIET)
    },

    /** Stream one turn. `onFrame` sees every event in order; resolves once the stream ends. */
    streamChat(req: ChatRequest, opts: { onFrame: (frame: SseFrame) => void; signal?: AbortSignal }): Promise<void> {
        return postEventStream(`${API}/chat/stream`, req, opts)
    },

    /** Follow an answer again after the connection dropped: every event after `after`, then live. */
    followTurn(turnId: string, after: string | undefined, opts: { onFrame: (frame: SseFrame) => void; signal?: AbortSignal }): Promise<void> {
        return getEventStream(`${API}/chat/turns/${encodeURIComponent(turnId)}/events`,
            { ...opts, headers: after ? { 'Last-Event-ID': after } : {} })
    },

    /** Stop an answer on the server; what it said so far is kept. */
    cancelTurn(turnId: string): Promise<void> {
        return authFetch<void>(`${API}/chat/turns/${encodeURIComponent(turnId)}/cancel`, { ...QUIET, method: 'POST' })
    },

    listConversations(limit = 30): Promise<{ items: ConversationSummary[] }> {
        return authFetch(`${API}/conversations?limit=${limit}`, QUIET)
    },

    getConversation(id: string): Promise<Conversation> {
        return authFetch<Conversation>(`${API}/conversations/${encodeURIComponent(id)}`, QUIET)
    },

    deleteConversation(id: string): Promise<void> {
        return authFetch<void>(`${API}/conversations/${encodeURIComponent(id)}`, { ...QUIET, method: 'DELETE' })
    },

    sendFeedback(messageId: string, rating: 1 | -1, comment?: string): Promise<void> {
        return authFetch<void>(`${API}/messages/${encodeURIComponent(messageId)}/feedback`,
            json('POST', comment ? { rating, comment } : { rating }))
    },

    draftQuery(req: DraftRequest, signal?: AbortSignal): Promise<DraftResponse> {
        return authFetch<DraftResponse>(`${API}/query/draft`, { ...json('POST', req), signal, timeoutMs: 60_000 })
    },

    listConcepts(dataSourceId?: string): Promise<{ items: Concept[] }> {
        const qs = dataSourceId ? `?dataSourceId=${encodeURIComponent(dataSourceId)}` : ''
        return authFetch(`${API}/concepts${qs}`, QUIET)
    },

    deleteConcept(id: string): Promise<void> {
        return authFetch<void>(`${API}/concepts/${encodeURIComponent(id)}`, { ...QUIET, method: 'DELETE' })
    },
    // `?viewId=` on these: someone who reads the view through a share reaches them through it.
    listSavedQuestions(viewId: string): Promise<{ items: SavedQuestion[] }> {
        return authFetch(`${savedPath(viewId)}?viewId=${encodeURIComponent(viewId)}`, QUIET)
    },
    saveQuestion(viewId: string, question: string): Promise<SavedQuestion> {
        return authFetch(`${savedPath(viewId)}?viewId=${encodeURIComponent(viewId)}`, json('POST', { question }))
    },
    removeSavedQuestion(viewId: string, id: string): Promise<void> {
        return authFetch<void>(`${savedPath(viewId)}/${encodeURIComponent(id)}?viewId=${encodeURIComponent(viewId)}`,
            { ...QUIET, method: 'DELETE' })
    },
    listWatches(): Promise<{ items: ImpactWatch[] }> {
        return authFetch(`${API}/watches`, QUIET)
    },
    /** Walks the lineage once to remember it — a few seconds. */
    watch(target: { viewId: string; urn: string; name: string; direction: 'downstream' | 'upstream' }): Promise<ImpactWatch> {
        return authFetch(`${API}/watches?viewId=${encodeURIComponent(target.viewId)}`, { ...json('POST', target), timeoutMs: 120_000 })
    },
    unwatch(id: string): Promise<void> {
        return authFetch<void>(`${API}/watches/${encodeURIComponent(id)}`, { ...QUIET, method: 'DELETE' })
    },
    /** Walk again the few watches not checked for a while; every watch back. */
    checkWatches(): Promise<{ items: ImpactWatch[] }> {
        return authFetch(`${API}/watches/check`, { ...QUIET, method: 'POST', timeoutMs: 180_000 })
    },
    markWatchSeen(id: string): Promise<ImpactWatch> {
        return authFetch(`${API}/watches/${encodeURIComponent(id)}/seen`, { ...QUIET, method: 'POST' })
    },
}

const savedPath = (viewId: string) => `${API}/views/${encodeURIComponent(viewId)}/questions`
