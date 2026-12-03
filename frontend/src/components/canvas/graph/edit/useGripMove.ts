/**
 * The grip: an entity dragged by it moves inside another — a change to the data, staged in the
 * draft — or to the top level. A plain drag of a card still only arranges the view; the grip is a
 * gesture of its own, offered only while the board takes edits.
 *
 * Nothing in it is React state: the chip under the pointer (GripGhost) reads its own store, the
 * target wears `data-gx-drop` and the board `data-gx-gesture`, written straight to the DOM, and
 * what lies under the pointer is read once a frame. Esc puts it down; near the board's edge the
 * board pans; the click a drop makes is swallowed, so the selection stays as it was.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, type PointerEvent as ReactPointerEvent } from 'react'
import { sameHint, type DropHintSpec } from '@/components/canvas/context-view/dropKind'
import { useReparentNode, type MoveVerdict } from '@/components/canvas/context-view/useReparentNode'
import { nodeIndexOf } from '@/lib/storeIndex'
import { useBranchStore } from '@/store/branchStore'
import { useCanvasStore } from '@/store/canvas'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { gripHint, resolveDropTarget, type DropHit, type DropTarget } from './dropTarget'

/** How far the pointer goes before a press on the grip becomes a drag. */
const THRESHOLD = 4
/** Within this far of the board's edge, the board pans… */
const EDGE = 40
/** …up to this much a frame, at the very edge. */
const PAN_MAX = 14

export interface GripView {
  /** The entity being moved. */
  id: string
  /** What a drop where the pointer is would do; none, nothing. */
  hint: DropHintSpec | null
}

/** What the chip under the pointer shows, and where — read by GripGhost alone, so the canvas
 *  never re-renders for a drag. */
export class GripStore {
  private view: GripView | null = null
  private el: HTMLElement | null = null
  private x = 0
  private y = 0
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  get = () => this.view
  set(view: GripView | null) {
    if (view === this.view) return
    this.view = view
    for (const l of this.listeners) l()
  }
  /** The chip's element, as it mounts (null as it goes): placed where the pointer is. */
  attach = (el: HTMLElement | null) => {
    this.el = el
    this.place()
  }
  moveTo(x: number, y: number) {
    this.x = x
    this.y = y
    this.place()
  }
  private place() {
    if (this.el) this.el.style.transform = `translate3d(${this.x}px, ${this.y}px, 0)`
  }
}

export interface GripMoveDeps {
  /** The board may change the graph now (asked again at every step and at the drop). */
  canWrite: () => boolean
  /** The container the board is focused inside (none: the whole graph). */
  scopeRoot: () => string | null
  /** What a board node stands for as a drop (`DropContext.standsFor`). */
  standsFor: (nodeId: string) => string | null | undefined
  nameOf: (id: string) => string
  /** The camera, to pan by near the board's edge. */
  camera: () => {
    getViewport: () => { x: number; y: number; zoom: number }
    setViewport: (v: { x: number; y: number; zoom: number }) => unknown
  } | null
  /** The grip is taken: what the pointer passes over lights nothing while it is held. */
  onTake?: () => void
}

interface Gesture {
  id: string
  pointerId: number
  board: HTMLElement
  x0: number
  y0: number
  x: number
  y: number
  /** Past the threshold: a drag, not a press. */
  live: boolean
  frame: number
  target: DropTarget | null
  hint: DropHintSpec | null
  /** Where the target wears its ring, and which. */
  marked: Element | null
  markedAs: string | null
  /** What a drop on each target would do, asked once a gesture (the store holds still meanwhile). */
  verdicts: Map<string, MoveVerdict>
  off: () => void
}

/** Deleted in this draft: staged, deleted with its container, or saved on the draft. */
function deletedInDraft(id: string): boolean {
  const node = nodeIndexOf(useCanvasStore.getState().nodes).get(id)
  if (node?.data?.isPending === 'delete') return true
  if (useBranchStore.getState().activeChangeSet?.byEntityId.get(id)?.status === 'removed') return true
  return useStagedChangesStore.getState().changes.some((c) => c.type.startsWith('delete') && (c.targetId === id || c.targetUrn === id))
}

const THROUGH: DropHit = { kind: 'through' }
const PANE: DropHit = { kind: 'pane' }
const OTHER: DropHit = { kind: 'other' }

/** What one element under the pointer is, to a drop. */
function hitOf(el: Element): DropHit {
  if (el.closest('[data-line-id]')) return THROUGH
  const node = el.closest<HTMLElement>('.react-flow__node')
  if (node) return { kind: 'node', id: node.dataset.id ?? '' }
  if (el.classList.contains('react-flow__pane')) return PANE
  // Layers drawn over the board's empty space (lines, lanes) are seen through; anything else
  // on top — the board's controls, a panel — is not the board.
  return el.closest('.react-flow__pane') ? THROUGH : OTHER
}

/** How far to pan along one axis, with the pointer at `p` between `lo` and `hi`. */
function push(p: number, lo: number, hi: number): number {
  if (p < lo + EDGE) return -PAN_MAX * Math.min(1, (lo + EDGE - p) / EDGE)
  if (p > hi - EDGE) return PAN_MAX * Math.min(1, (p - (hi - EDGE)) / EDGE)
  return 0
}

export function useGripMove(deps: GripMoveDeps) {
  const { verdict, topLevelVerdict, reparent, moveToTopLevel } = useReparentNode()
  const live = useRef({ ...deps, verdict, topLevelVerdict, reparent, moveToTopLevel })
  useLayoutEffect(() => {
    live.current = { ...deps, verdict, topLevelVerdict, reparent, moveToTopLevel }
  })
  const store = useMemo(() => new GripStore(), [])
  const gesture = useRef<Gesture | null>(null)

  const end = useCallback(() => {
    const g = gesture.current
    if (!g) return
    gesture.current = null
    g.off()
    if (g.frame) cancelAnimationFrame(g.frame)
    g.marked?.removeAttribute('data-gx-drop')
    g.board.removeAttribute('data-gx-gesture')
    try {
      if (g.board.hasPointerCapture?.(g.pointerId)) g.board.releasePointerCapture(g.pointerId)
    } catch { /* the pointer is gone already */ }
    store.set(null)
  }, [store])

  /** Where the pointer is now: the target, what a drop there would do, and its ring. */
  const aim = useCallback((g: Gesture) => {
    const L = live.current
    const hits = document.elementsFromPoint(g.x, g.y).map(hitOf)
    const target = resolveDropTarget(hits, { dragged: g.id, scopeRoot: L.scopeRoot(), standsFor: L.standsFor })
    const asked = (key: string, ask: () => MoveVerdict) => {
      let v = g.verdicts.get(key)
      if (!v) g.verdicts.set(key, (v = ask()))
      return v
    }
    const hint = gripHint(target, {
      isDeleted: deletedInDraft,
      verdict: (parentId) => asked(parentId, () => L.verdict(g.id, parentId)),
      topVerdict: () => asked('', () => L.topLevelVerdict(g.id)),
      nameOf: L.nameOf,
    })
    g.target = target
    if (!sameHint(hint, g.hint)) {
      g.hint = hint
      store.set({ id: g.id, hint })
    }
    // The ring: on the target's own card or frame; on the whole board for the top, or for the
    // container the board is focused inside (not drawn).
    const el = !target || !hint ? null
      : target.kind === 'entity' ? g.board.querySelector(`.react-flow__node[data-id="${CSS.escape(target.id)}"]`) ?? g.board
        : g.board
    const as = hint?.kind ?? null
    if (el !== g.marked || as !== g.markedAs) {
      g.marked?.removeAttribute('data-gx-drop')
      if (el && as) el.setAttribute('data-gx-drop', as)
      g.marked = el
      g.markedAs = as
    }
  }, [store])

  /** Near the board's edge (the pointer still on it), the board pans under the pointer. */
  const pan = useCallback((g: Gesture): boolean => {
    const camera = live.current.camera()
    const r = g.board.getBoundingClientRect()
    if (!camera || g.x < r.left || g.x > r.right || g.y < r.top || g.y > r.bottom) return false
    const dx = push(g.x, r.left, r.right)
    const dy = push(g.y, r.top, r.bottom)
    if (!dx && !dy) return false
    const v = camera.getViewport()
    camera.setViewport({ x: v.x - dx, y: v.y - dy, zoom: v.zoom })
    return true
  }, [])

  const drop = useCallback((g: Gesture) => {
    if (!g.live) { end(); return }
    aim(g)
    const { id, target, hint } = g
    end()
    // The click this release makes would select what it lands on, or clear the selection.
    const swallow = (e: MouseEvent) => { e.stopPropagation(); e.preventDefault() }
    window.addEventListener('click', swallow, { capture: true, once: true })
    setTimeout(() => window.removeEventListener('click', swallow, { capture: true }), 0)
    const L = live.current
    if (!target || !hint || !L.canWrite()) return
    // A refusal says why, as a notice (`useReparentNode`); a target deleted in the draft takes nothing.
    if (target.kind === 'top') L.moveToTopLevel(id)
    else if (!deletedInDraft(target.id)) L.reparent(id, target.id)
  }, [aim, end])

  /** The grip is pressed: from here the pointer carries the entity. */
  const start = useCallback((id: string, event: ReactPointerEvent) => {
    if (event.button !== 0 || gesture.current || !live.current.canWrite()) return
    const board = (event.currentTarget as Element).closest<HTMLElement>('.gx-board')
    // Not while another gesture holds the board (a link being drawn).
    if (!board || board.hasAttribute('data-gx-gesture')) return
    event.preventDefault()
    const g: Gesture = {
      id, pointerId: event.pointerId, board,
      x0: event.clientX, y0: event.clientY, x: event.clientX, y: event.clientY,
      live: false, frame: 0, target: null, hint: null, marked: null, markedAs: null,
      verdicts: new Map(), off: () => {},
    }
    // Once a frame while the pointer moves — and on, while it rests at the board's edge.
    const step = () => {
      g.frame = 0
      if (gesture.current !== g) return
      if (!live.current.canWrite()) { end(); return }
      const panned = pan(g)
      aim(g)
      if (panned) g.frame = requestAnimationFrame(step)
    }
    const onMove = (e: PointerEvent) => {
      if (e.pointerId !== g.pointerId) return
      // Let go somewhere the board never heard of (outside the window).
      if (e.buttons === 0) { end(); return }
      g.x = e.clientX
      g.y = e.clientY
      if (!g.live) {
        if (Math.hypot(g.x - g.x0, g.y - g.y0) < THRESHOLD) return
        g.live = true
        board.setAttribute('data-gx-gesture', 'grip')
        try { board.setPointerCapture?.(g.pointerId) } catch { /* not a pointer the board can hold */ }
        live.current.onTake?.()
        store.set({ id, hint: null })
      }
      store.moveTo(g.x, g.y)
      if (!g.frame) g.frame = requestAnimationFrame(step)
    }
    const onUp = (e: PointerEvent) => {
      if (e.pointerId !== g.pointerId) return
      g.x = e.clientX
      g.y = e.clientY
      drop(g)
    }
    const onCancel = (e: PointerEvent) => { if (e.pointerId === g.pointerId) end() }
    // Before anything else hears it: Esc puts the entity down, and does nothing more.
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || !g.live) return
      e.preventDefault()
      e.stopImmediatePropagation()
      end()
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onCancel)
    window.addEventListener('keydown', onKey, true)
    g.off = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onCancel)
      window.removeEventListener('keydown', onKey, true)
    }
    gesture.current = g
  }, [aim, drop, end, pan, store])

  useEffect(() => end, [end])

  return { store, start, cancel: end }
}
