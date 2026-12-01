/**
 * What the reader points at on the board, and what that lights — kept outside React.
 *
 * A card, a row or a line under the pointer lights its lines, in the lineage direction colours
 * (what flows out of it, what flows into it), and the entities at their other ends, and dims the
 * rest; a selection lights its lines and dims nothing. Each line and card reads its own light with
 * a primitive selector, so pointing at a card re-renders only what it lights and what it stopped
 * lighting — one notification per change of what is pointed at.
 */
import { createContext, useContext, useSyncExternalStore } from 'react'
import type { LineageMotion } from '@/store/preferences'
import { CALM_MOTION_AT, MOTION_FOCUS_LIMIT } from '../../context-view/lineMotion'
import type { BoardLine } from '../model/lines'
import { reducedMotion } from '../motion'

/** 'in': flows into what is pointed at; 'out': flows out of it; 'on': the line pointed at. A '+'
 *  after it: the line moves. '' unlit. */
export type LineLight = '' | 'in' | 'out' | 'on' | 'in+' | 'out+' | 'on+'
/** 'self': pointed at; 'in'/'out': at the far end of a lit line (upstream / downstream); 'host':
 *  holds a lit row or tile. '' unlit. */
export type EntityLight = '' | 'self' | 'in' | 'out' | 'host'

const RANK: Record<EntityLight, number> = { '': 0, host: 1, in: 2, out: 2, self: 3 }

/** The classes a light puts on what it lights. */
export const lightClass = (light: EntityLight) => light && `gx-lit gx-lit-${light}`

export class BoardFocus {
  private byId = new Map<string, BoardLine>()
  private byEntity = new Map<string, BoardLine[]>()
  private entity: string | null = null
  private line: string | null = null
  private selection: readonly string[] = []
  private motion: LineageMotion = 'focus'
  private hoverLights = true
  private lineLights = new Map<string, LineLight>()
  private entityLights = new Map<string, EntityLight>()
  private dims = false
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  lineLight = (id: string): LineLight => this.lineLights.get(id) ?? ''
  entityLight = (id: string): EntityLight => this.entityLights.get(id) ?? ''
  /** A hover lights part of the board: the rest is dimmed. */
  dimming = () => this.dims
  pointedEntity = () => this.entity
  /** Every line meeting an entity (its card, rows, tile) or a node. */
  linesOf = (id: string): readonly BoardLine[] => this.byEntity.get(id) ?? []

  /** The board's lines changed. */
  setLines(lines: readonly BoardLine[]) {
    this.byId = new Map(lines.map((l) => [l.id, l]))
    this.byEntity = new Map()
    for (const l of lines) {
      for (const key of new Set([l.sourceEntity, l.targetEntity, l.source.node, l.target.node])) {
        const list = this.byEntity.get(key)
        if (list) list.push(l)
        else this.byEntity.set(key, [l])
      }
    }
    this.update()
  }

  /** What is under the pointer: an entity (card, row, tile) or a line, or nothing. */
  point(entity: string | null, line: string | null = null) {
    if (entity === this.entity && line === this.line) return
    this.entity = entity
    this.line = line
    this.update()
  }

  select(ids: readonly string[]) {
    if (ids.length === this.selection.length && ids.every((id, i) => id === this.selection[i])) return
    this.selection = ids
    this.update()
  }

  /** The reader's line motion, and whether a hover lights anything (not in Edge density's
   *  On click). */
  configure(motion: LineageMotion, hoverLights: boolean) {
    if (motion === this.motion && hoverLights === this.hoverLights) return
    this.motion = motion
    this.hoverLights = hoverLights
    this.update()
  }

  private update() {
    const lines = new Map<string, LineLight>()
    const entities = new Map<string, EntityLight>()
    const mark = (id: string, light: EntityLight) => {
      if (RANK[light] > RANK[entities.get(id) ?? '']) entities.set(id, light)
    }
    const lightFrom = (focus: string, partners: boolean) => {
      for (const l of this.byEntity.get(focus) ?? []) {
        const out = l.sourceEntity === focus || l.source.node === focus
        lines.set(l.id, out ? 'out' : 'in')
        if (!partners) continue
        // The card a pointed-at row (or footer) is drawn in stays lit.
        const near = out ? l.source : l.target
        if (near.node !== focus) mark(near.node, 'host')
        const far = out ? l.target : l.source
        const farEntity = out ? l.targetEntity : l.sourceEntity
        // Up- or downstream only along lineage: what a link joins is simply lit.
        mark(farEntity, l.kind === 'link' ? 'host' : out ? 'out' : 'in')
        if (far.node !== farEntity) mark(far.node, 'host')
      }
    }
    const pointedLine = this.hoverLights && this.line ? this.byId.get(this.line) : undefined
    if (pointedLine) {
      lines.set(pointedLine.id, 'on')
      for (const [entity, node] of [[pointedLine.sourceEntity, pointedLine.source.node], [pointedLine.targetEntity, pointedLine.target.node]]) {
        mark(entity, 'self')
        if (node !== entity) mark(node, 'host')
      }
    } else if (this.hoverLights && this.entity) {
      lightFrom(this.entity, true)
      if (lines.size > 0) mark(this.entity, 'self')
    } else {
      for (const id of this.selection) lightFrom(id, false)
    }
    // What moves: the lit lines — none when motion is off, and in the calm motion, none of a crowd.
    const off = this.motion === 'off' || reducedMotion()
    const crowd = this.motion === 'calm' && lines.size > CALM_MOTION_AT
    let moving = 0
    for (const [id, light] of lines) {
      // A link carries no flow: it never moves.
      if (this.byId.get(id)?.kind === 'link') continue
      if (!off && (!crowd || light === 'on') && moving < MOTION_FOCUS_LIMIT) {
        lines.set(id, `${light}+` as LineLight)
        moving++
      }
    }
    this.lineLights = lines
    this.entityLights = entities
    this.dims = entities.size > 0
    for (const l of this.listeners) l()
  }
}

export const BoardFocusContext = createContext<BoardFocus | null>(null)

const NO_FOCUS = new BoardFocus()
const useFocus = () => useContext(BoardFocusContext) ?? NO_FOCUS

export function useLineLight(id: string): LineLight {
  const focus = useFocus()
  return useSyncExternalStore(focus.subscribe, () => focus.lineLight(id), () => '')
}

export function useEntityLight(id: string): EntityLight {
  const focus = useFocus()
  return useSyncExternalStore(focus.subscribe, () => focus.entityLight(id), () => '')
}

export function usePointedEntity(): string | null {
  const focus = useFocus()
  return useSyncExternalStore(focus.subscribe, focus.pointedEntity, () => null)
}

/** Whether the pointer is on this entity — a boolean, so a move re-renders the two it concerns. */
export function useIsPointedAt(id: string): boolean {
  const focus = useFocus()
  return useSyncExternalStore(focus.subscribe, () => focus.pointedEntity() === id, () => false)
}

export function useBoardFocus(): BoardFocus {
  return useFocus()
}
