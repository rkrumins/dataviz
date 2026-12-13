/**
 * Composer — where the question is typed. It grows with what is written (to a point, then
 * scrolls); Enter asks, Shift+Enter starts a new line, Esc closes the panel. While an answer
 * streams, Send becomes Stop.
 *
 * It sits in the rail's keyboard scope (`ai-chat`), so the canvas's shortcuts never see these
 * keys: Backspace here deletes a letter, not the node selected on the canvas.
 *
 * `@` names an entity or a view: a list of matches opens under the caret's word (↑↓ to move,
 * Enter or Tab to pick, Esc to close it), and what was picked goes with the question while its
 * `@name` is still in the text.
 */
import { forwardRef, useId, useImperativeHandle, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowUp, Box, LayoutGrid, Square } from 'lucide-react'
import { Kbd } from '@/components/ui/Kbd'
import { SuggestionListbox, suggestionOptionId } from '@/components/ui/SuggestionListbox'
import { cn } from '@/lib/utils'
import { mentionAt } from '@/features/reviews/comments/mentions'
import type { Mention } from '../api/types'
import { useMentionSuggestions, type MentionScope, type MentionSuggestion } from '../lib/useMentionSuggestions'

const MAX_HEIGHT_PX = 200
/** What one question may name with `@`. */
const MAX_MENTIONS = 5

export interface ComposerHandle {
    focus: () => void
    /** Put a question in the box (a starter prompt chosen to edit). */
    fill: (text: string) => void
}

export const Composer = forwardRef<ComposerHandle, {
    onSend: (text: string, mentions: Mention[]) => void
    onStop: () => void
    onEscape: () => void
    streaming: boolean
    disabled?: boolean
    placeholder: string
    footer?: ReactNode
    /** Where `@` looks for entities. Views are found anywhere the person can read. */
    mentionScope?: MentionScope
}>(function Composer({ onSend, onStop, onEscape, streaming, disabled = false, placeholder, footer, mentionScope = {} }, ref) {
    const [value, setValue] = useState('')
    const [caret, setCaret] = useState(0)
    const [picked, setPicked] = useState<Map<string, Mention>>(() => new Map())
    const [active, setActive] = useState(0)
    const [closedAt, setClosedAt] = useState<number | null>(null)
    const area = useRef<HTMLTextAreaElement>(null)
    const listId = `ai-mention-${useId().replace(/:/g, '')}`
    useImperativeHandle(ref, () => ({
        focus: () => area.current?.focus(),
        fill: (text) => { setValue(text); setPicked(new Map()); area.current?.focus() },
    }), [])

    const at = mentionAt(value, caret)
    const mentioning = !!at && closedAt !== at.start
    const { items: suggestions, loading } = useMentionSuggestions(mentioning ? at!.query : null, mentionScope)
    const listOpen = mentioning && suggestions.length > 0
    const activeIndex = Math.min(active, Math.max(0, suggestions.length - 1))

    const pick = (m: MentionSuggestion) => {
        if (!at) return
        const next = `${value.slice(0, at.start)}@${m.name} ${value.slice(caret)}`
        const pos = at.start + m.name.length + 2
        setValue(next)
        setCaret(pos)
        setPicked((prev) => new Map(prev).set(m.id, { kind: m.kind, id: m.id, name: m.name }))
        setActive(0)
        requestAnimationFrame(() => {
            area.current?.focus()
            area.current?.setSelectionRange(pos, pos)
        })
    }

    useLayoutEffect(() => {
        const el = area.current
        if (!el) return
        el.style.height = 'auto'
        el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT_PX)}px`
    }, [value])

    const canSend = !disabled && !streaming && value.trim().length > 0
    const send = () => {
        if (!canSend) return
        const text = value.trim()
        onSend(text, [...picked.values()].filter((m) => text.includes(`@${m.name}`)).slice(0, MAX_MENTIONS))
        setValue('')
        setPicked(new Map())
    }

    return (
        <div className="shrink-0 border-t border-glass-border px-3 pb-3 pt-2.5">
            <div className={cn(
                'flex items-end gap-2 rounded-2xl border border-glass-border bg-canvas px-3 py-2 shadow-sm transition-shadow',
                'focus-within:border-accent-lineage/50 focus-within:ring-2 focus-within:ring-accent-lineage/15',
            )}>
                <textarea
                    ref={area}
                    rows={1}
                    value={value}
                    disabled={disabled}
                    onChange={(e) => { setValue(e.target.value); setCaret(e.target.selectionStart); setClosedAt(null) }}
                    onSelect={(e) => setCaret(e.currentTarget.selectionStart)}
                    onKeyDown={(e) => {
                        if (listOpen) {
                            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                                e.preventDefault()
                                const step = e.key === 'ArrowDown' ? 1 : suggestions.length - 1
                                setActive((activeIndex + step) % suggestions.length)
                                return
                            }
                            if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
                                e.preventDefault()
                                pick(suggestions[activeIndex])
                                return
                            }
                        }
                        if (mentioning && e.key === 'Escape') {
                            e.preventDefault()
                            e.stopPropagation()
                            setClosedAt(at!.start)
                            return
                        }
                        if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                            e.preventDefault()
                            send()
                        } else if (e.key === 'Escape') {
                            e.preventDefault()
                            e.stopPropagation()
                            onEscape()
                        }
                    }}
                    aria-label="Ask the assistant"
                    role="combobox"
                    aria-expanded={listOpen}
                    aria-controls={listOpen ? listId : undefined}
                    aria-autocomplete="list"
                    aria-activedescendant={listOpen ? suggestionOptionId(listId, activeIndex) : undefined}
                    aria-busy={loading || undefined}
                    placeholder={placeholder}
                    className="max-h-[200px] min-h-[1.5rem] flex-1 resize-none bg-transparent py-1 text-sm leading-6 text-ink outline-none placeholder:text-ink-muted/80 disabled:opacity-60"
                />
                {streaming ? (
                    <button type="button" onClick={onStop} aria-label="Stop the answer"
                            className="mb-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-ink text-canvas transition-opacity hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40">
                        <Square className="h-3.5 w-3.5 fill-current" aria-hidden />
                    </button>
                ) : (
                    <button type="button" onClick={send} disabled={!canSend} aria-label="Send"
                            className="mb-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-accent-lineage to-violet-600 text-white shadow-sm shadow-accent-lineage/25 transition-opacity hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40 disabled:opacity-35 disabled:shadow-none">
                        <ArrowUp className="h-4 w-4" aria-hidden />
                    </button>
                )}
            </div>
            {listOpen && (
                <SuggestionListbox
                    id={listId}
                    label="Entities and views to name"
                    anchorRef={area}
                    items={suggestions}
                    getKey={(m) => `${m.kind}:${m.id}`}
                    activeIndex={activeIndex}
                    onActiveChange={setActive}
                    onPick={pick}
                    rowHeight={32}
                    narrowing
                    className="text-xs"
                    renderItem={(m) => {
                        const Icon = m.kind === 'view' ? LayoutGrid : Box
                        return (
                            <span className="flex min-w-0 items-center gap-2">
                                <Icon className="h-3.5 w-3.5 shrink-0 text-ink-muted" aria-hidden />
                                <span className="min-w-0 flex-1 truncate font-medium text-ink">{m.name}</span>
                                <span className="shrink-0 text-2xs text-ink-muted">{m.hint}</span>
                            </span>
                        )
                    }}
                />
            )}
            <div className="mt-1.5 flex items-center justify-between gap-2 px-1 text-2xs text-ink-muted">
                <span className="min-w-0 truncate">{footer}</span>
                <span className="inline-flex shrink-0 items-center gap-1">
                    @ to name · <Kbd shortcut="shift+enter" /> new line
                </span>
            </div>
        </div>
    )
})
