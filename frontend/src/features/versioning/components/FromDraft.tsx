import { useEffect, useRef, useState } from 'react'
import { GitBranch } from 'lucide-react'
import { cn } from '@/lib/utils'

/** Where a published revision came from: its draft's name (when the message doesn't already say
 *  it) and what that draft says of itself, a promotion's origin among them. A note cut off at its
 *  two lines, at the width it has, opens in full. */
export function FromDraft({ name, note }: { name: string | null; note: string | null }) {
  const [open, setOpen] = useState(false)
  const [clipped, setClipped] = useState(false)
  const noteRef = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    const el = noteRef.current
    if (!el || open) return
    const watch = new ResizeObserver(() => setClipped(el.scrollHeight > el.clientHeight + 1))
    watch.observe(el)
    return () => watch.disconnect()
  }, [note, open])
  return (
    <div className="mt-1.5 flex items-start gap-1.5 min-w-0 rounded-lg bg-black/[0.025] dark:bg-white/[0.03] px-2 py-1.5">
      <GitBranch className="w-3 h-3 mt-0.5 shrink-0 text-ink-muted" aria-hidden />
      <div className="min-w-0 flex-1 text-[11px] leading-snug">
        {name && <p className="truncate font-medium text-ink-secondary" title={`From draft “${name}”`}>From draft “{name}”</p>}
        {note && <p ref={noteRef} className={cn('text-ink-muted break-words', !open && 'line-clamp-2')}>{note}</p>}
        {(open || clipped) && (
          <button type="button" onClick={() => setOpen(o => !o)} aria-expanded={open}
            className="mt-0.5 text-[11px] font-medium text-accent-lineage hover:underline">
            {open ? 'Show less' : 'Show all'}
          </button>
        )}
      </div>
    </div>
  )
}
