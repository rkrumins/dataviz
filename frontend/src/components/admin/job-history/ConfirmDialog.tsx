import { createPortal } from 'react-dom'
import { AnimatePresence, motion } from 'framer-motion'
import { Loader2, Play } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Backdrop } from '@/components/ui/Backdrop'
import { ReasonField } from '@/components/activity/ReasonField'
import type { ReasonAudience } from '@/components/activity/reasonPresets'
import type { ReasonDraft } from '@/components/activity/useReasonDraft'

export function ConfirmDialog({
    open,
    title,
    message,
    confirmLabel,
    confirmColor = 'bg-red-500 hover:bg-red-600 shadow-md',
    confirmIcon: ConfirmIcon,
    onConfirm,
    onCancel,
    loading,
    reason,
    reasonAudience = 'workspace',
    reasonNote,
    accent = 'from-red-500 to-red-400',
}: {
    open: boolean
    title: string
    message: string
    confirmLabel: string
    confirmColor?: string
    confirmIcon: typeof Play
    onConfirm: () => void
    onCancel: () => void
    loading?: boolean
    /** Ask why, optionally: the caller takes the draft in `onConfirm`. */
    reason?: ReasonDraft
    reasonAudience?: ReasonAudience
    reasonNote?: string
    /** The bar across the top; red unless the change is not a destructive one. */
    accent?: string
}) {
    if (!open) return null
    return createPortal(
        <>
            {/* A confirm sits above the panels and drawers it is asked from (60–61), as DangerConfirmDialog does. */}
            <Backdrop open={open} onClick={() => !loading && onCancel()} zClassName="z-[80]" className="bg-black/50" />
            <div className="fixed inset-0 z-[81] flex items-center justify-center p-4 pointer-events-none">
            <AnimatePresence>
                <motion.div
                    initial={{ scale: 0.96, opacity: 0 }}
                    animate={{ scale: 1, opacity: 1 }}
                    exit={{ scale: 0.96, opacity: 0 }}
                    transition={{ duration: 0.12 }}
                    onClick={e => e.stopPropagation()}
                    className="pointer-events-auto w-full max-w-md rounded-2xl bg-canvas-elevated border border-glass-border shadow-lg overflow-hidden"
                    role="dialog"
                    aria-modal="true"
                >
                    <div className={cn('h-1 bg-gradient-to-r', accent)} />
                    <div className="p-6">
                        <h3 className="text-lg font-bold text-ink mb-2">{title}</h3>
                        <p className="text-sm text-ink-muted leading-relaxed">{message}</p>
                        {reason && (
                            <ReasonField
                                draft={reason}
                                audience={reasonAudience}
                                note={reasonNote}
                                disabled={loading}
                                autoFocus
                                onSubmit={() => { if (!loading) onConfirm() }}
                                onEscape={() => { if (!loading) onCancel() }}
                                className="mt-4"
                            />
                        )}
                    </div>
                    <div className="flex justify-end gap-3 px-6 pb-6">
                        <button
                            onClick={onCancel}
                            disabled={loading}
                            className="px-4 py-2 rounded-xl text-sm font-medium text-ink-muted hover:bg-black/5 dark:hover:bg-white/5 transition-colors disabled:opacity-50"
                        >
                            Cancel
                        </button>
                        <button
                            onClick={onConfirm}
                            disabled={loading}
                            className={cn('px-4 py-2 rounded-xl text-sm font-semibold text-white transition-colors disabled:opacity-50 flex items-center gap-2', confirmColor)}
                        >
                            {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <ConfirmIcon className="w-4 h-4" />}
                            {confirmLabel}
                        </button>
                    </div>
                </motion.div>
            </AnimatePresence>
            </div>
        </>,
        document.body,
    )
}
