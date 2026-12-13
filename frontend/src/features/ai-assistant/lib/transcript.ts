/**
 * A conversation as the panel shows it: the person's questions and the assistant's answers, each
 * answer built up event by event as it streams (`applyFrame`), or read back whole from a stored
 * conversation (`turnsFromConversation`). Pure: the same frames always build the same answer.
 *
 * A `snapshot` frame — sent to a reader who reconnected where the answer's events aren't kept —
 * replaces the answer so far with the whole of it.
 */
import type {
    AssistantAction, Block, Clarification, Conversation, Step, StoredMessage, TurnError,
} from '../api/types'
import type { SseFrame } from './sseStream'

export type TurnStatus = 'streaming' | 'ok' | 'clarify' | 'error' | 'stopped'

export interface UserTurn {
    role: 'user'
    id: string
    text: string
    /** The stored question (`meta.userMessageId`), once known: what editing or answering again replaces. */
    messageId?: string
}

export interface AssistantTurn {
    role: 'assistant'
    /** Local id while streaming; the stored message's once known. */
    id: string
    /** The stored message (`meta.messageId`) — what feedback is about. */
    messageId: string | null
    text: string
    blocks: Block[]
    steps: Step[]
    actions: AssistantAction[]
    followups: string[]
    status: TurnStatus
    error: TurnError | null
    feedback: 1 | -1 | null
    /** Set from the `done` frame: the stream finished, rather than being cut off. */
    finished: boolean
    /** The connection dropped mid-answer and is being made again. */
    reconnecting?: boolean
    /** Waiting for a free model slot: how many are ahead, counting this one. */
    queuedAt?: number
}

export type Turn = UserTurn | AssistantTurn

let seq = 0
export const localId = (prefix: string) => `${prefix}_local_${Date.now().toString(36)}_${(seq++).toString(36)}`

export function emptyAssistantTurn(id = localId('msg')): AssistantTurn {
    return {
        role: 'assistant', id, messageId: null, text: '', blocks: [], steps: [], actions: [], followups: [],
        status: 'streaming', error: null, feedback: null, finished: false,
    }
}

function parse(data: string): unknown {
    try { return JSON.parse(data) } catch { return undefined }
}

const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)

function upsertStep(steps: Step[], step: Step): Step[] {
    const at = steps.findIndex((s) => s.id === step.id)
    if (at === -1) return [...steps, step]
    const next = steps.slice()
    next[at] = { ...steps[at], ...step }
    return next
}

/** Steps still "running" when the answer ends, settled the way the answer did. */
function settleSteps(steps: Step[], status: TurnStatus): Step[] {
    if (!steps.some((s) => s.status === 'running')) return steps
    const to = status === 'error' ? 'error' : 'done'
    return steps.map((s) => (s.status === 'running' ? { ...s, status: to } : s))
}

/** One event of the stream, applied to the answer it belongs to. Unknown events change nothing. */
export function applyFrame(turn: AssistantTurn, frame: SseFrame): AssistantTurn {
    const data = parse(frame.data)
    switch (frame.event) {
        case 'meta':
            return isObject(data) && typeof data.messageId === 'string' ? { ...turn, messageId: data.messageId } : turn
        case 'step':
            return isObject(data) && typeof data.id === 'string'
                ? { ...turn, steps: upsertStep(turn.steps, data as unknown as Step) } : turn
        case 'text':
            return isObject(data) && typeof data.delta === 'string' ? { ...turn, text: turn.text + data.delta } : turn
        case 'block': {
            if (!isObject(data) || typeof data.id !== 'string' || typeof data.type !== 'string') return turn
            if (turn.blocks.some((b) => b.id === data.id)) return turn
            return { ...turn, blocks: [...turn.blocks, data as unknown as Block] }
        }
        case 'clarify': {
            if (!isObject(data) || typeof data.id !== 'string') return turn
            const clarify: Block = { id: data.id, type: 'clarify', data: { ...(data as unknown as Clarification), answered: false } }
            return { ...turn, blocks: [...turn.blocks.filter((b) => b.id !== data.id), clarify], status: 'clarify' }
        }
        case 'actions':
            return Array.isArray(data) ? { ...turn, actions: [...turn.actions, ...(data as AssistantAction[])] } : turn
        case 'followups':
            return Array.isArray(data) ? { ...turn, followups: data.filter((q): q is string => typeof q === 'string') } : turn
        case 'error': {
            const err = isObject(data) ? data : {}
            return {
                ...turn, status: 'error', queuedAt: undefined,
                error: { code: typeof err.code === 'string' ? err.code : 'internal', message: typeof err.message === 'string' ? err.message : '' },
            }
        }
        case 'queued':
            return isObject(data) && typeof data.position === 'number'
                ? { ...turn, queuedAt: data.position > 0 ? data.position : undefined } : turn
        case 'snapshot':
            return isObject(data) ? fromSnapshot(turn, data) : turn
        case 'done': {
            const said = isObject(data) ? data.status : undefined
            const status: TurnStatus = turn.status === 'error' || said === 'error' ? 'error'
                : said === 'clarify' || turn.status === 'clarify' ? 'clarify'
                    : said === 'stopped' ? 'stopped' : 'ok'
            return { ...turn, status, finished: true, queuedAt: undefined, steps: settleSteps(turn.steps, status) }
        }
        default:
            return turn
    }
}

/** The whole answer so far, as a reader elsewhere is sent it; its end still comes as `done`. */
function fromSnapshot(turn: AssistantTurn, snap: Record<string, unknown>): AssistantTurn {
    const list = <T,>(v: unknown, fallback: T[]): T[] => (Array.isArray(v) ? (v as T[]) : fallback)
    const err = isObject(snap.error) ? snap.error : null
    const status: TurnStatus = snap.status === 'error' ? 'error' : snap.status === 'clarify' ? 'clarify' : turn.status
    return {
        ...turn,
        messageId: typeof snap.messageId === 'string' ? snap.messageId : turn.messageId,
        text: typeof snap.text === 'string' ? snap.text : turn.text,
        blocks: list<Block>(snap.blocks, turn.blocks),
        steps: list<Step>(snap.steps, turn.steps),
        actions: list<AssistantAction>(snap.actions, turn.actions),
        followups: list<unknown>(snap.followups, turn.followups).filter((q): q is string => typeof q === 'string'),
        status,
        error: status === 'error' && err
            ? { code: typeof err.code === 'string' ? err.code : 'internal', message: typeof err.message === 'string' ? err.message : '' }
            : turn.error,
    }
}

/** The answer did not come to an end of its own: stopped by the person, or cut off. */
export function endTurn(turn: AssistantTurn, how: 'stopped' | TurnError): AssistantTurn {
    if (turn.finished && how !== 'stopped') return turn
    if (how === 'stopped') return { ...turn, status: 'stopped', steps: settleSteps(turn.steps, 'stopped') }
    return { ...turn, status: 'error', error: how, steps: settleSteps(turn.steps, 'error') }
}

/** A clarification answered here: it shows what was chosen, and asks no more. */
export function markClarified(turn: AssistantTurn, clarificationId: string, optionId?: string): AssistantTurn {
    return {
        ...turn,
        blocks: turn.blocks.map((b) => (b.type === 'clarify' && b.id === clarificationId
            ? { ...b, data: { ...b.data, answered: true, ...(optionId ? { chosen: optionId } : {}) } } : b)),
    }
}

function fromStored(m: StoredMessage): Turn {
    if (m.role === 'user') return { role: 'user', id: m.id, text: m.content, messageId: m.id }
    const status: TurnStatus = m.status === 'error' || m.status === 'interrupted' ? 'error'
        : m.status === 'clarify' ? 'clarify' : m.status === 'stopped' ? 'stopped' : 'ok'
    return {
        role: 'assistant', id: m.id, messageId: m.id, text: m.content ?? '',
        blocks: m.blocks ?? [], steps: m.steps ?? [], actions: m.actions ?? [], followups: m.followups ?? [],
        status, error: status === 'error' ? { code: m.status === 'interrupted' ? 'interrupted' : 'internal', message: '' } : null,
        feedback: m.feedback ?? null, finished: true,
    }
}

export function turnsFromConversation(c: Conversation): Turn[] {
    return c.messages.map(fromStored)
}

/**
 * The question an answer answers, if it can be asked again in place: stored, and typed by the
 * person rather than a choice they picked in a clarification card (asking a choice's label
 * again as a question would be a different question).
 */
export function replaceableQuestion(turns: Turn[], answerId: string): UserTurn | null {
    const at = turns.findIndex((t) => t.id === answerId)
    for (let i = at - 1; i >= 0; i--) {
        const t = turns[i]
        if (t.role !== 'user') continue
        return t.messageId && !answersAChoice(turns, i) ? t : null
    }
    return null
}

/** Whether the question at `index` is a choice picked in the card just before it. */
export function answersAChoice(turns: Turn[], index: number): boolean {
    const before = turns[index - 1]
    return before?.role === 'assistant' && before.blocks.some((b) => b.type === 'clarify')
}

/** The answer as plain text, for Copy: its words, then what its cards found. */
export function answerAsText(turn: AssistantTurn): string {
    const parts = [turn.text.trim()]
    for (const b of turn.blocks) {
        if (b.type === 'results') {
            parts.push(`${b.data.title} — ${b.data.total.toLocaleString()}${b.data.totalExact ? '' : '+'}`,
                ...b.data.items.map((e) => `- ${e.name} (${e.type})${e.why ? ` — ${e.why}` : ''}`))
        } else if (b.type === 'chart') {
            parts.push(`${b.data.title} — ${b.data.total.toLocaleString()}${b.data.totalExact ? '' : '+'}`,
                ...b.data.series.map((r) => `- ${r.label}: ${r.count.toLocaleString()}`))
        } else if (b.type === 'impact') {
            parts.push(b.data.summary)
        } else if (b.type === 'overview') {
            const ends = b.data.ends?.items ?? []
            parts.push([b.data.about.name, b.data.about.description].filter(Boolean).join(' — '),
                ...b.data.stages.map((st, i) => `${i + 1}. ${st.types.map((t) => t.label).join(', ')}`),
                ...(ends.length ? [`Produces: ${ends.map((e) => e.name).join(', ')}`] : []),
                ...b.data.coverage.map((c) => `- ${c.label}: ${c.count ?? '?'} of ${c.of}`))
        } else if (b.type === 'profile') {
            parts.push(b.data.target.name, ...b.data.signals.map((sg) => `- ${sg.label}: ${sg.state} — ${sg.evidence}`))
        } else if (b.type === 'derivation') {
            parts.push(`How ${b.data.target.name} is calculated`, ...b.data.formula.map((f) => `- ${f.label ?? f.key}: ${f.value}`))
        } else if (b.type === 'citations') {
            parts.push(...b.data.items.map((c) => `[${c.n}] ${c.title}${c.section ? ` — ${c.section}` : ''}${c.href ? ` (${c.href})` : ''}`))
        }
    }
    return parts.filter(Boolean).join('\n\n')
}
