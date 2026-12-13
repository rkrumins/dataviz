/**
 * The chat, outside React: one turn at a time — the question goes on screen, the answer streams
 * in beneath it, and Stop ends it where it is. Kept out of the rail so folding the rail away
 * neither stops an answer nor loses the conversation.
 *
 * Frames are applied in batches (every frame one network chunk carried, in one store update),
 * so a fast stream re-renders the answer once per chunk, not once per word.
 *
 * The answer is made on the server whether or not this tab is listening. A stream cut off before
 * its end is followed again from the last event it delivered — after 1, 2, 4… seconds, giving up
 * after a minute without progress — so a network blip, a laptop waking or a proxy timing out
 * costs nothing. Stop asks the server to stop; opening another conversation only stops listening.
 *
 * Other tabs are told (`tabSync`): one showing the same conversation follows a new answer live,
 * and picks up one that finished without it.
 */
import { queryClient } from '@/lib/queryClient'
import { aiErrorCode, aiService } from '../api/aiService'
import { AI_CONVERSATIONS_KEY, AI_WATCHES_KEY, aiConversationKey, aiSavedKey } from '../api/aiQueries'
import type { AssistantPersona, ChatContext, ClarificationAnswer, Conversation } from '../api/types'
import { useAssistantStore } from '../store/assistantStore'
import { abortError, isAbortError, type SseFrame } from './sseStream'
import { onOtherTabs, tellOtherTabs } from './tabSync'
import {
    applyFrame, emptyAssistantTurn, endTurn, localId, markClarified, turnsFromConversation, type AssistantTurn,
} from './transcript'

interface Flight {
    controller: AbortController
    /** The answer on the server (`meta.turnId`), once known: what reconnecting follows and Stop stops. */
    turnId: string | null
}

let inFlight: Flight | null = null

/** How long to keep trying to reconnect without any progress. */
export const RECONNECT_GIVE_UP_MS = 60_000
const RECONNECT_FIRST_MS = 1_000
const RECONNECT_MAX_MS = 8_000

export function isStreaming(): boolean {
    return inFlight !== null
}

export interface SendInput {
    message: string
    persona: AssistantPersona
    context: ChatContext
    /** Answering a clarification instead of asking anew. */
    clarification?: ClarificationAnswer & { label?: string; turnId?: string }
    /** Ask this instead of a question already asked (its turn on screen), replacing it and what followed. */
    replacing?: { turnId: string; messageId: string }
}

export async function sendMessage(input: SendInput): Promise<void> {
    if (inFlight) return
    const store = useAssistantStore.getState()
    const text = input.message.trim()
    if (!text && !input.clarification) return

    if (input.clarification?.turnId) {
        const { turnId, id, optionId } = input.clarification
        store.updateTurn(turnId, (t) => markClarified(t, id, optionId))
    }
    if (input.replacing) {
        if (!text) return
        store.truncateFrom(input.replacing.turnId)
    }
    const answer = emptyAssistantTurn()
    const question = localId('q')
    store.appendTurns({ role: 'user', id: question, text: text || input.clarification?.label || '' }, answer)

    const { conversationId } = useAssistantStore.getState()
    await stream(answer.id, null, (onFrame, signal) => aiService.streamChat({
        ...(conversationId ? { conversationId } : {}),
        ...(input.replacing ? { replaceFrom: input.replacing.messageId } : {}),
        message: text,
        persona: input.persona,
        context: input.context,
        ...(input.clarification ? {
            clarification: { id: input.clarification.id, optionId: input.clarification.optionId, remember: input.clarification.remember },
        } : {}),
    }, { onFrame, signal }), question)
}

type Open = (onFrame: (frame: SseFrame) => void, signal: AbortSignal) => Promise<void>

/** Read an answer into the turn `answerId` on screen, reconnecting until it ends. */
async function stream(answerId: string, turnId: string | null, open: Open, questionId?: string): Promise<void> {
    const flight: Flight = { controller: new AbortController(), turnId }
    inFlight = flight
    const { signal } = flight.controller
    const pending: SseFrame[] = []
    let scheduled = false
    let lastId: string | undefined
    let ended = false
    let progressAt = Date.now()

    const update = (fn: (t: AssistantTurn) => AssistantTurn) => useAssistantStore.getState().updateTurn(answerId, fn)
    const flush = () => {
        scheduled = false
        if (pending.length === 0) return
        const frames = pending.splice(0)
        for (const f of frames) {
            if (f.id) lastId = f.id
            if (f.event === 'done') ended = true
            // A stopped turn (or one left for a new chat) names no conversation any more.
            if (f.event !== 'meta' || signal.aborted) continue
            try {
                const meta = JSON.parse(f.data) as { conversationId?: unknown; turnId?: unknown; userMessageId?: unknown }
                if (typeof meta.turnId === 'string') flight.turnId = meta.turnId
                if (questionId && typeof meta.userMessageId === 'string') {
                    useAssistantStore.getState().adoptUserMessageId(questionId, meta.userMessageId)
                }
                if (typeof meta.conversationId === 'string' && useAssistantStore.getState().conversationId !== meta.conversationId) {
                    useAssistantStore.getState().setConversationId(meta.conversationId)
                }
                if (questionId && typeof meta.conversationId === 'string' && flight.turnId) {
                    tellOtherTabs({ type: 'turn-started', conversationId: meta.conversationId, turnId: flight.turnId })
                }
            } catch { /* a malformed meta names nothing */ }
        }
        update((t) => frames.reduce(applyFrame, t.reconnecting ? { ...t, reconnecting: false } : t))
    }
    const onFrame = (frame: SseFrame) => {
        progressAt = Date.now()
        pending.push(frame)
        if (!scheduled) { scheduled = true; queueMicrotask(flush) }
    }
    const end = (how: Parameters<typeof endTurn>[1]) => update((t) => endTurn({ ...t, reconnecting: false }, how))

    try {
        let delay = RECONNECT_FIRST_MS
        for (let attempt = open; ;) {
            let failure: unknown = null
            try {
                await attempt(onFrame, signal)
            } catch (e) {
                failure = e
            }
            flush()
            if (ended) break
            if (isAbortError(failure)) throw failure
            const status = (failure as { status?: number } | null)?.status
            // Refused (a 4xx: no permission, no such answer, over the limit), or nothing to follow.
            if (failure && status !== undefined && status < 500) {
                if (attempt !== open && status === 404) { end({ code: 'interrupted', message: '' }); return }
                throw failure
            }
            // Nothing to follow yet: the question never reached an answer.
            if (!flight.turnId && failure) throw failure
            if (!flight.turnId || Date.now() - progressAt > RECONNECT_GIVE_UP_MS) {
                end({ code: 'interrupted', message: 'The answer stopped before it finished.' })
                return
            }
            update((t) => ({ ...t, reconnecting: true }))
            await wait(delay, signal)
            delay = Math.min(delay * 2, RECONNECT_MAX_MS)
            const following = flight.turnId
            const after = lastId
            attempt = (onFrameAgain, sig) => aiService.followTurn(following, after, { onFrame: onFrameAgain, signal: sig })
        }
    } catch (e) {
        flush()
        if (isAbortError(e)) end('stopped')
        else end({ code: aiErrorCode(e) ?? 'request_failed', message: e instanceof Error ? e.message : String(e) })
    } finally {
        if (inFlight === flight) inFlight = null
        const conversationId = useAssistantStore.getState().conversationId
        if (flight.turnId && conversationId) tellOtherTabs({ type: 'turn-finished', conversationId, turnId: flight.turnId })
        // Finished while the rail was folded away: the launcher says a new answer is ready.
        if (!signal.aborted && !useAssistantStore.getState().open) useAssistantStore.getState().setUnread(true)
        void queryClient.invalidateQueries({ queryKey: AI_CONVERSATIONS_KEY })
    }
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
        if (signal.aborted) { reject(abortError()); return }
        const timer = setTimeout(() => { signal.removeEventListener('abort', onAbort); resolve() }, ms)
        const onAbort = () => { clearTimeout(timer); reject(abortError()) }
        signal.addEventListener('abort', onAbort, { once: true })
    })
}

/** Stop the answer: the server stops making it, and what it said so far stays. */
export function stopStreaming(): void {
    const flight = inFlight
    if (!flight) return
    if (flight.turnId) void aiService.cancelTurn(flight.turnId).catch(() => { /* it ends on its own */ })
    flight.controller.abort()
}

/** Stop listening; the answer is still made, and saved, on the server. */
function detach(): void {
    inFlight?.controller.abort()
}

/** A new conversation: clears the screen; an answer on its way is still finished and saved. */
export function startNewChat(): void {
    detach()
    useAssistantStore.getState().newChat()
}

/** Put a stored conversation on screen — and follow its answer if one is still being made. */
export async function openConversation(id: string): Promise<void> {
    detach()
    const store = useAssistantStore.getState()
    store.showConversation(id, [], true)
    try {
        const c = await queryClient.fetchQuery<Conversation>({
            queryKey: aiConversationKey(id),
            queryFn: () => aiService.getConversation(id),
            staleTime: 0,
        })
        if (useAssistantStore.getState().conversationId !== id) return
        const running = c.runningTurnId
        const answer = running ? { ...emptyAssistantTurn(running), messageId: running } : null
        useAssistantStore.getState().showConversation(id, [...turnsFromConversation(c), ...(answer ? [answer] : [])])
        if (answer && running && !inFlight) {
            await stream(answer.id, running, (onFrame, signal) => aiService.followTurn(running, undefined, { onFrame, signal }))
        }
    } catch (e) {
        if (useAssistantStore.getState().conversationId !== id) return
        const failed: AssistantTurn = {
            ...emptyAssistantTurn(), status: 'error', finished: true,
            error: { code: aiErrorCode(e) ?? 'request_failed', message: e instanceof Error ? e.message : String(e) },
        }
        useAssistantStore.getState().showConversation(id, [failed])
    }
}

export async function deleteConversation(id: string): Promise<void> {
    await aiService.deleteConversation(id)
    tellOtherTabs({ type: 'conversation-deleted', conversationId: id })
    if (useAssistantStore.getState().conversationId === id) startNewChat()
    queryClient.removeQueries({ queryKey: aiConversationKey(id) })
    await queryClient.invalidateQueries({ queryKey: AI_CONVERSATIONS_KEY })
}

/** Rate an answer; the rating shows at once, and reverts if the server refused it. */
export async function rateAnswer(turnId: string, messageId: string, rating: 1 | -1, comment?: string): Promise<void> {
    const before = useAssistantStore.getState().turns.find((t) => t.id === turnId)
    const previous = before?.role === 'assistant' ? before.feedback : null
    useAssistantStore.getState().updateTurn(turnId, (t) => ({ ...t, feedback: rating }))
    try {
        await aiService.sendFeedback(messageId, rating, comment)
    } catch (e) {
        useAssistantStore.getState().updateTurn(turnId, (t) => ({ ...t, feedback: previous }))
        throw e
    }
}

/** What another tab did, here: follow its answer, leave a deleted conversation, refresh lists. */
onOtherTabs((m) => {
    if (m.type === 'watches-changed') { void queryClient.invalidateQueries({ queryKey: AI_WATCHES_KEY }); return }
    if (m.type === 'saved-changed') { void queryClient.invalidateQueries({ queryKey: aiSavedKey(m.viewId) }); return }
    void queryClient.invalidateQueries({ queryKey: AI_CONVERSATIONS_KEY })
    const shown = useAssistantStore.getState()
    if (shown.conversationId !== m.conversationId) return
    if (m.type === 'conversation-deleted') { startNewChat(); return }
    if (inFlight) return
    // Started there: follow it here. Finished there while this tab wasn't following: show it.
    const here = shown.turns.some((t) => t.role === 'assistant' && (t.id === m.turnId || t.messageId === m.turnId) && t.finished)
    if (m.type === 'turn-started' || !here) void openConversation(m.conversationId)
})
