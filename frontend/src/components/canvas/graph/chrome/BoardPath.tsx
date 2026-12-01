/**
 * Where the board is: the whole graph, then each container the reader focused inside, outermost
 * first — every step a way back out. A deep path keeps its two innermost steps in view and folds
 * the rest into a menu.
 */
import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import { ChevronRight, Ellipsis, Network } from 'lucide-react'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { resolveEntityName } from '@/lib/entityDisplayName'
import { nodeIndexOf } from '@/lib/storeIndex'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { cn } from '@/lib/utils'
import { useCanvasStore } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'

/** Steps shown before the middle of a path folds away. */
const SHOWN = 3

function useStep(id: string) {
  const node = useCanvasStore((s) => nodeIndexOf(s.nodes).get(id))
  const persona = usePersonaMode()
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  return {
    name: resolveEntityName(node?.data, persona, id),
    icon: type?.visual?.icon ?? generateIconFallback(typeId),
    color: type?.visual?.color ?? generateColorFromType(typeId),
  }
}

const crumb = 'inline-flex items-center gap-1.5 h-9 px-2.5 rounded-xl text-sm whitespace-nowrap min-w-0 transition-colors'

function Step({ id, current, onGo }: { id: string; current: boolean; onGo: () => void }) {
  const { name, icon, color } = useStep(id)
  const body = (
    <>
      <span className="w-5 h-5 rounded-md flex items-center justify-center flex-shrink-0" style={{ background: `${color}22` }}>
        <DynamicIcon name={icon} className="w-3.5 h-3.5" style={{ color }} />
      </span>
      <span className="truncate max-w-[180px]">{name}</span>
    </>
  )
  return current ? (
    <span className={cn(crumb, 'font-semibold text-ink')} aria-current="location" title={name}>{body}</span>
  ) : (
    <button type="button" className={cn(crumb, 'text-ink-secondary hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.07]')} onClick={onGo} title={`Back out to ${name}`}>
      {body}
    </button>
  )
}

function FoldedStep({ id, onGo }: { id: string; onGo: () => void }) {
  const { name, icon, color } = useStep(id)
  return (
    <DropdownMenu.Item
      className="flex items-center gap-2 px-2.5 py-1.5 text-xs text-ink rounded-lg cursor-pointer outline-none hover:bg-accent-lineage/10 focus:bg-accent-lineage/10"
      onSelect={onGo}
    >
      <DynamicIcon name={icon} className="w-3.5 h-3.5 flex-shrink-0" style={{ color }} />
      <span className="truncate">{name}</span>
    </DropdownMenu.Item>
  )
}

const Sep = () => <ChevronRight className="w-3.5 h-3.5 flex-shrink-0 text-ink-muted/60" aria-hidden />

export function BoardPath({ scope, onGo }: {
  /** The containers focused inside, outermost first. */
  scope: readonly string[]
  /** Go to a depth: 0 is the whole graph, n the n-th container of the path. */
  onGo: (depth: number) => void
}) {
  const folded = scope.length > SHOWN ? scope.slice(0, scope.length - 2) : []
  const shown = folded.length > 0 ? scope.slice(-2) : scope
  const firstShownDepth = scope.length - shown.length + 1
  return (
    <nav aria-label="Where the board is" className="flex items-center gap-0.5 min-w-0">
      {scope.length === 0 ? (
        <span className={cn(crumb, 'font-semibold text-ink font-display')} aria-current="location">
          <Network className="w-[18px] h-[18px] text-accent-lineage" /> Graph
        </span>
      ) : (
        <button type="button" className={cn(crumb, 'text-ink-secondary hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.07] font-display')} onClick={() => onGo(0)} title="Back out to the whole graph">
          <Network className="w-[18px] h-[18px] text-accent-lineage" /> Graph
        </button>
      )}
      {folded.length > 0 && (
        <>
          <Sep />
          <DropdownMenu.Root modal={false}>
            <DropdownMenu.Trigger asChild>
              <button type="button" className={cn(crumb, 'text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.07]')} aria-label="More of the path">
                <Ellipsis className="w-4 h-4" />
              </button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Portal>
              <DropdownMenu.Content
                sideOffset={6}
                align="start"
                className="min-w-[200px] max-w-[320px] bg-canvas-elevated/95 backdrop-blur-xl border border-black/[0.10] dark:border-white/[0.08] rounded-xl shadow-2xl shadow-black/20 dark:shadow-black/40 p-1.5 z-50 animate-in fade-in zoom-in-95"
              >
                {folded.map((id, i) => <FoldedStep key={id} id={id} onGo={() => onGo(i + 1)} />)}
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>
        </>
      )}
      {shown.map((id, i) => (
        <span key={id} className="contents">
          <Sep />
          <Step id={id} current={i === shown.length - 1} onGo={() => onGo(firstShownDepth + i)} />
        </span>
      ))}
    </nav>
  )
}
