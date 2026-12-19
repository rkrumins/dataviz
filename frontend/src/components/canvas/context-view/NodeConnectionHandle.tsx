/**
 * NodeConnectionHandle — the hover-reveal affordance on a node card's right edge
 * that starts a connection. Drag it to a target, or just click it: a press that
 * barely moves arms the connection, and the next click on a card picks the
 * target (useEdgeConnect). pointerdown stops propagation so it never triggers
 * the card's HTML5 drag (layer assignment) or selection. Shown only in
 * authoring (draft) mode.
 */
import type { PointerEvent as ReactPointerEvent } from 'react'
import * as LucideIcons from 'lucide-react'
import { cn } from '@/lib/utils'

export interface NodeConnectionHandleProps {
  visible: boolean
  /** Begin a connection drag from this node at the given viewport point. */
  onBeginConnect: (start: { x: number; y: number }) => void
  /** Pressed from the keyboard — Enter or Space on it, a click no pointer made — with where it
   *  is on screen. Without it, such a press does nothing. */
  onActivate?: (at: { x: number; y: number }) => void
  /** For the pointer alone: drawn as no control at all, for where none may sit (an option holds
   *  none) — what it sits on offers the keyboard its own way to link. */
  pointerOnly?: boolean
}

export function NodeConnectionHandle({ visible, onBeginConnect, onActivate, pointerOnly = false }: NodeConnectionHandleProps) {
  const props = {
    'data-connect-handle': true,
    title: 'Click, then click the target — or drag to it',
    // pointerdown (not click) so the drag starts immediately; stop propagation
    // + prevent default so the card's dragstart/selection never fire.
    onPointerDown: (e: ReactPointerEvent) => {
      e.preventDefault()
      e.stopPropagation()
      onBeginConnect({ x: e.clientX, y: e.clientY })
    },
    className: cn(
      'absolute -right-2.5 top-1/2 -translate-y-1/2 z-20 w-5 h-5 rounded-full',
      'flex items-center justify-center cursor-crosshair',
      'bg-accent-lineage text-white shadow-md ring-2 ring-canvas-elevated',
      'transition-opacity duration-150',
      visible ? 'opacity-100' : 'opacity-0 pointer-events-none',
    ),
  }
  if (pointerOnly) {
    return (
      <span {...props} aria-hidden onClick={(e) => { e.preventDefault(); e.stopPropagation() }}>
        <LucideIcons.Plus className="w-3 h-3" />
      </span>
    )
  }
  return (
    <button
      type="button"
      {...props}
      aria-label="Connect — click, then click the target (or drag to it)"
      onClick={(e) => {
        e.preventDefault()
        e.stopPropagation()
        // A pointer's click ends the press that began the connection; one from the keys has no
        // pointer behind it (detail 0).
        if (e.detail !== 0 || !onActivate) return
        const r = e.currentTarget.getBoundingClientRect()
        onActivate({ x: r.left + r.width / 2, y: r.top + r.height / 2 })
      }}
    >
      <LucideIcons.Plus className="w-3 h-3" />
    </button>
  )
}

export default NodeConnectionHandle
