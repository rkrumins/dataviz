/**
 * What rides the pointer while the grip is held: the entity being moved, as a small card, and under
 * it what a drop where the pointer is would do (DropHint: "Move inside Billing · changes the data",
 * "Move to the top level · …", or why not). Portaled to the page, above everything; placed by the
 * gesture straight on its element, so following the pointer renders nothing.
 */
import { useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'
import { DropHint } from '@/components/canvas/context-view/DropHint'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { resolveEntityName } from '@/lib/entityDisplayName'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { usePersonaMode } from '@/store/persona'
import { useBoardEntity } from '../state/boardTrace'
import type { GripStore, GripView } from './useGripMove'

export function GripGhost({ store }: { store: GripStore }) {
  const view = useSyncExternalStore(store.subscribe, store.get, () => null)
  if (!view) return null
  return createPortal(<Ghost view={view} attach={store.attach} />, document.body)
}

function Ghost({ view, attach }: { view: GripView; attach: (el: HTMLElement | null) => void }) {
  const node = useBoardEntity(view.id)
  const persona = usePersonaMode()
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  const name = resolveEntityName(node?.data, persona, view.id)
  const color = type?.visual?.color ?? generateColorFromType(typeId)
  const { hint } = view
  return (
    <div ref={attach} className="fixed left-0 top-0 z-[1000] pointer-events-none" data-testid="grip-ghost">
      <div className="translate-x-3 translate-y-3 flex flex-col items-start gap-1.5">
        <div className="flex items-center gap-2 h-9 max-w-[260px] pl-1.5 pr-3 rounded-xl bg-canvas-elevated border border-black/[0.08] dark:border-white/[0.12] shadow-[0_10px_28px_-10px_rgb(0_0_0/0.45)] rotate-[-1.5deg]">
          <span className="w-6 h-6 rounded-lg flex items-center justify-center flex-shrink-0" style={{ background: `${color}22` }}>
            <DynamicIcon name={type?.visual?.icon ?? generateIconFallback(typeId)} className="w-3.5 h-3.5" style={{ color }} />
          </span>
          <span className="truncate text-[12.5px] font-semibold text-ink">{name}</span>
        </div>
        {hint && <DropHint kind={hint.kind} title={hint.title} detail={hint.detail} />}
      </div>
    </div>
  )
}
