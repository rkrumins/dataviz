/**
 * React Flow's `ViewportPortal` — the board's layers (lines, branches, Flow's headers, the
 * overview) drawn in the viewport, so they pan and zoom with the cards — without its cost: React
 * Flow's looks its target up on every change to the flow's store (each camera frame among them),
 * and the target comes after every drawn card, so each look walks the whole board's DOM. This one
 * looks it up once.
 */
import { useMemo, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useStore, type ReactFlowState } from '@xyflow/react'

const domNodeOf = (s: ReactFlowState) => s.domNode

export function ViewportPortal({ children }: { children: ReactNode }) {
  const domNode = useStore(domNodeOf)
  const target = useMemo(() => domNode?.querySelector('.react-flow__viewport-portal') ?? null, [domNode])
  return target ? createPortal(children, target) : null
}
