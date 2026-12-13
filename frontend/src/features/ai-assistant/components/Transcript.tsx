/**
 * Transcript — the conversation, oldest first. It follows a streaming answer down while the
 * person is reading at the bottom, and stays put once they scroll up to read something earlier.
 *
 * A long conversation stays quick: turns out of sight are skipped by the browser's layout and
 * paint (`content-visibility: auto`, keeping the height they last had), yet stay in the page —
 * find-in-page and a screen reader still reach every one of them.
 */
import { useLayoutEffect, useRef } from 'react'
import { Skeleton } from '@/components/ui/Skeleton'
import { answersAChoice, replaceableQuestion, type Turn } from '../lib/transcript'
import type { ClarificationChoice } from './blocks/ClarificationCard'
import { AssistantMessage, UserMessage } from './MessageView'

/** Within this far of the bottom counts as "reading at the bottom". */
const STICK_PX = 96

/** What a screen reader is told about the latest answer, politely: one short line per change. */
function announcement(turn: Turn | undefined): string {
    if (turn?.role !== 'assistant') return ''
    if (turn.status === 'streaming') {
        if (turn.reconnecting) return 'Connection lost — reconnecting to the answer…'
        if (turn.queuedAt) return turn.queuedAt > 1 ? `Waiting for the model: number ${turn.queuedAt} in line.` : 'Waiting for the model: you’re next.'
        return 'Working on an answer…'
    }
    if (!turn.finished && turn.status !== 'stopped' && turn.status !== 'error') return ''
    return turn.status === 'stopped' ? 'Answer stopped.' : turn.status === 'error' ? 'The answer failed.' : 'Answer ready.'
}

/** Turns out of sight are laid out at the height they last had (this, before they ever were). */
const OFFSCREEN = '[content-visibility:auto] [contain-intrinsic-size:auto_200px]'

export function Transcript({ turns, loading, busy, onAsk, onRetry, onEdit, onSave, onClarify, onOther }: {
    turns: Turn[]
    loading: boolean
    busy: boolean
    onAsk: (question: string) => void
    /** Answer again, in place of this answer. */
    onRetry: (assistantTurnId: string) => void
    /** Ask an edited question in place of one already asked, and of everything after it. */
    onEdit?: (questionTurnId: string, messageId: string, text: string) => void
    /** Keep a question on the view for its readers. Absent off a view. */
    onSave?: (text: string) => Promise<unknown>
    onClarify: (turnId: string, clarificationId: string, choice: ClarificationChoice) => void
    onOther: (turnId: string, clarificationId: string, text: string) => void
}) {
    const scroller = useRef<HTMLDivElement>(null)
    const stick = useRef(true)

    useLayoutEffect(() => {
        const el = scroller.current
        if (el && stick.current) el.scrollTop = el.scrollHeight
    }, [turns])

    const lastAssistant = [...turns].reverse().find((t) => t.role === 'assistant')

    return (
        <div
            ref={scroller}
            onScroll={(e) => {
                const el = e.currentTarget
                stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < STICK_PX
            }}
            className="min-h-0 flex-1 overflow-y-auto custom-scrollbar"
        >
            <div role="log" aria-label="Conversation" aria-live="polite" aria-relevant="additions" className="space-y-5 px-3.5 py-4">
                {loading && (
                    <div className="space-y-3" aria-label="Loading the conversation">
                        <Skeleton className="ml-auto h-8 w-2/3 rounded-2xl" />
                        <Skeleton className="h-3 w-11/12" /><Skeleton className="h-3 w-4/5" /><Skeleton className="h-24 w-full rounded-xl" />
                    </div>
                )}
                {turns.map((t, i) => (
                    <div key={t.id} className={OFFSCREEN}>
                        {t.role === 'user' ? (
                            <UserMessage
                                text={t.text}
                                disabled={busy}
                                onEdit={onEdit && t.messageId && !answersAChoice(turns, i)
                                    ? (text) => onEdit(t.id, t.messageId!, text) : undefined}
                                onSave={onSave && !answersAChoice(turns, i) ? onSave : undefined}
                            />
                        ) : (
                            <AssistantMessage
                                turn={t}
                                isLast={t === lastAssistant}
                                busy={busy && t !== lastAssistant}
                                onAsk={onAsk}
                                onRetry={() => onRetry(t.id)}
                                onRegenerate={t === lastAssistant && replaceableQuestion(turns, t.id) ? () => onRetry(t.id) : undefined}
                                onClarify={onClarify}
                                onOther={onOther}
                            />
                        )}
                    </div>
                ))}
            </div>
            <div aria-live="polite" className="sr-only">{announcement(lastAssistant)}</div>
        </div>
    )
}
