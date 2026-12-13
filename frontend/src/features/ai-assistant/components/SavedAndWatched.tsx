/**
 * What the welcome keeps for the person: the questions saved to this view (asked as their own,
 * with their own permissions), and the impacts they watch that have changed since they looked.
 */
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ArrowUpRight, Bookmark, Eye, X } from 'lucide-react'
import { IconButton } from '@/components/ui/Button'
import { queryClient } from '@/lib/queryClient'
import { AI_WATCHES_KEY, aiSavedKey, useAiAvailable, useSavedQuestions, useWatches } from '../api/aiQueries'
import { aiService } from '../api/aiService'
import type { ImpactWatch } from '../api/types'
import { tellOtherTabs } from '../lib/tabSync'
import { changeWords, watchQuestion } from '../lib/watches'

const ROW = 'group flex w-full items-center gap-2.5 rounded-xl border border-glass-border bg-canvas px-3 py-2.5 text-left text-sm text-ink shadow-sm transition-colors hover:border-accent-lineage/40 hover:bg-accent-lineage/5 focus-within:ring-2 focus-within:ring-accent-lineage/40'

export function SavedQuestions({ viewId, onAsk }: { viewId: string; onAsk: (question: string) => void }) {
    const saved = useSavedQuestions(viewId, useAiAvailable('data'))
    const remove = useMutation({
        mutationFn: (id: string) => aiService.removeSavedQuestion(viewId, id),
        onSettled: () => {
            tellOtherTabs({ type: 'saved-changed', viewId })
            return queryClient.invalidateQueries({ queryKey: aiSavedKey(viewId) })
        },
    }, queryClient)
    const items = saved.data?.items ?? []
    if (items.length === 0) return null
    return (
        <section className="mt-5 w-full text-left" aria-label="Saved for this view">
            <h4 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-ink-muted">
                <Bookmark className="h-3.5 w-3.5" aria-hidden />Saved for this view
            </h4>
            <ul className="space-y-2">
                {items.map((q) => (
                    <li key={q.id} className={ROW}>
                        <button type="button" onClick={() => onAsk(q.question)} className="min-w-0 flex-1 text-left focus-visible:outline-none"
                                title={q.createdByName ? `Saved by ${q.createdByName}` : undefined}>
                            {q.question}
                        </button>
                        {q.canRemove && (
                            <IconButton size="sm" icon={X} label={`Remove “${q.question}” from this view`}
                                        disabled={remove.isPending} onClick={() => remove.mutate(q.id)} />
                        )}
                        <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-ink-muted transition-colors group-hover:text-accent-lineage" aria-hidden />
                    </li>
                ))}
            </ul>
        </section>
    )
}

export function ChangedWatches({ onShow }: { onShow: (w: ImpactWatch) => void }) {
    const watches = useWatches(useAiAvailable('data'))
    const [hidden, setHidden] = useState<Set<string>>(() => new Set())
    const changed = (watches.data?.items ?? []).filter((w) => w.changed && !hidden.has(w.id))
    if (changed.length === 0) return null
    const show = (w: ImpactWatch) => {
        setHidden((h) => new Set(h).add(w.id))
        void aiService.markWatchSeen(w.id).finally(() => {
            tellOtherTabs({ type: 'watches-changed' })
            return queryClient.invalidateQueries({ queryKey: AI_WATCHES_KEY })
        })
        onShow(w)
    }
    return (
        <section className="mt-5 w-full text-left" aria-label="Changed since you looked">
            <h4 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-ink-muted">
                <Eye className="h-3.5 w-3.5" aria-hidden />Changed since you looked
            </h4>
            <ul className="space-y-2">
                {changed.map((w) => (
                    <li key={w.id} className={ROW}>
                        <button type="button" onClick={() => show(w)} className="min-w-0 flex-1 text-left focus-visible:outline-none">
                            <span className="block font-medium">{watchQuestion(w)}</span>
                            <span className="line-clamp-2 block text-xs text-ink-muted">{changeWords(w)}</span>
                        </button>
                        <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-ink-muted transition-colors group-hover:text-accent-lineage" aria-hidden />
                    </li>
                ))}
            </ul>
        </section>
    )
}
