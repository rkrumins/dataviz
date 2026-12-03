/**
 * Where the selection sits: a glass pill at the top of the board — the containers above the
 * selected entity, from below where the board is focused, then the entity itself. Pointing at a
 * step shows it on the board (its island and tab, its Tree route and what hangs below it, its cards
 * in Flow); a click selects it and goes there. A deep trail keeps its last three steps in view and
 * folds the rest into a menu.
 */
import { useEffect, useRef } from 'react'
import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import { Panel } from '@xyflow/react'
import { ChevronRight, Ellipsis } from 'lucide-react'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { cn } from '@/lib/utils'
import { useBoardFocus } from '../state/boardFocus'
import { FoldedStep } from './BoardPath'
import { useStep } from './useStep'

/** Steps shown before the start of a trail folds away. */
const SHOWN = 3

const STEP = 'nodrag nopan inline-flex items-center gap-1.5 h-7 px-2 rounded-full text-[12.5px] whitespace-nowrap min-w-0 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40'

function TrailStep({ id, last, onGo }: { id: string; last: boolean; onGo: (id: string) => void }) {
  const { name, icon, color } = useStep(id)
  const focus = useBoardFocus()
  const pointing = useRef(false)
  // A step that goes away under the pointer stops showing itself.
  useEffect(() => () => { if (pointing.current) focus.show(null) }, [focus])
  return (
    <button
      type="button"
      className={cn(STEP, last ? 'font-semibold text-ink' : 'text-ink-secondary hover:text-ink', 'hover:bg-black/[0.05] dark:hover:bg-white/[0.08]')}
      title={last ? name : `Go to ${name}`}
      aria-current={last ? 'location' : undefined}
      onPointerEnter={() => { pointing.current = true; focus.show(id) }}
      onPointerLeave={() => { pointing.current = false; focus.show(null) }}
      onClick={() => { pointing.current = false; focus.show(null); onGo(id) }}
    >
      <span className="w-[18px] h-[18px] rounded-[5px] flex items-center justify-center flex-shrink-0" style={{ background: `${color}24` }}>
        <DynamicIcon name={icon} className="w-3 h-3" style={{ color }} />
      </span>
      <span className="truncate max-w-[180px]">{name}</span>
    </button>
  )
}

const Sep = () => <ChevronRight className="w-3 h-3 flex-shrink-0 text-ink-muted/60" aria-hidden />

export function BoardTrail({ steps, onGo }: {
  /** The containers above the selection below the board's focus, outermost first, then it. */
  steps: readonly string[]
  /** Select this step and go there. */
  onGo: (id: string) => void
}) {
  const focus = useBoardFocus()
  const folded = steps.length > SHOWN + 1 ? steps.slice(0, steps.length - SHOWN) : []
  const shown = folded.length > 0 ? steps.slice(-SHOWN) : steps
  return (
    <Panel position="top-center" className="!mt-3 nodrag nopan">
      <nav
        aria-label="Where the selection is"
        className="gx-trail glass-panel-subtle rounded-full flex items-center gap-0.5 p-1 shadow-lg max-w-[min(760px,calc(100vw-48px))] animate-in fade-in slide-in-from-top-1 duration-150"
      >
        {folded.length > 0 && (
          <>
            <DropdownMenu.Root modal={false}>
              <DropdownMenu.Trigger asChild>
                <button type="button" className={cn(STEP, 'text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08]')} aria-label="More of the trail">
                  <Ellipsis className="w-4 h-4" />
                </button>
              </DropdownMenu.Trigger>
              <DropdownMenu.Portal>
                <DropdownMenu.Content
                  sideOffset={6}
                  align="start"
                  className="min-w-[200px] max-w-[320px] max-h-[var(--radix-dropdown-menu-content-available-height)] overflow-y-auto bg-canvas-elevated/95 backdrop-blur-xl border border-black/[0.10] dark:border-white/[0.08] rounded-xl shadow-2xl shadow-black/20 dark:shadow-black/40 p-1.5 z-50 animate-in fade-in zoom-in-95"
                  onPointerLeave={() => focus.show(null)}
                >
                  {folded.map((id) => <FoldedStep key={id} id={id} onGo={() => { focus.show(null); onGo(id) }} onPoint={(p) => focus.show(p)} />)}
                </DropdownMenu.Content>
              </DropdownMenu.Portal>
            </DropdownMenu.Root>
            <Sep />
          </>
        )}
        {shown.map((id, i) => (
          <span key={id} className="contents">
            {i > 0 && <Sep />}
            <TrailStep id={id} last={i === shown.length - 1} onGo={onGo} />
          </span>
        ))}
      </nav>
    </Panel>
  )
}
