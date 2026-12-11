/**
 * What the reader points at on the board, and what that lights — kept outside React.
 *
 * A card, a row or a line under the pointer lights its lines, in the lineage direction colours
 * (what flows out of it, what flows into it), and the entities at their other ends, and dims the
 * rest; a selection lights its lines and dims nothing. Each line and card reads its own light with
 * a primitive selector, so pointing at a card re-renders only what it lights and what it stopped
 * lighting — one notification per change of what is pointed at.
 *
 * It also says where the reader is: what they point at — a card, a row, a tile, or the island or
 * section around the pointer — or a step of the board's chrome they point at (`show`), or else what
 * they selected; and the containers above it, each lit on its way to the top of the board (its
 * island's tab, its Tree route, its cards in Flow). That light never dims a line.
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

/** Where the reader is: 'here' — what they point at, or a step of the board's chrome they point
 *  at, or else what they selected; 'path' — a container above it. '' neither. */
export type PathLight = '' | 'here' | 'path'

/** The most containers a path walks up (and the guard against a containment cycle). */
const PATH_MAX = 64
const NO_PATH: readonly string[] = []

/** The classes a light puts on what it lights. */
export const lightClass = (light: EntityLight) => light && `gx-lit gx-lit-${light}`
/** The class where the reader is puts on what it lights. */
export const pathClass = (light: PathLight) => (light === 'here' ? 'gx-here' : light === 'path' ? 'gx-on-path' : '')

export class BoardFocus {
  private byId = new Map<string, BoardLine>()
  private byEntity = new Map<string, BoardLine[]>()
  private entity: string | null = null
  private line: string | null = null
  /** The open container whose body is under the pointer (not its header, nor a card in it). */
  private within: string | null = null
  private selection: readonly string[] = []
  private parentOf: (id: string) => string | undefined = () => undefined
  /** A step of the board's chrome under the pointer (the selection trail, the navigator). */
  private shown: string | null = null
  private here: string | null = null
  /** The containers above `here`, outermost first, then it. */
  private path: readonly string[] = NO_PATH
  private pathStale = false
  private pathLights = new Map<string, PathLight>()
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
  pathLight = (id: string): PathLight => this.pathLights.get(id) ?? ''
  /** Where the reader is (see `PathLight`). */
  hereId = () => this.here
  /** The containers above where the reader is, outermost first, then it — the same array until it
   *  changes. */
  litPath = () => this.path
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

  /** What is under the pointer: an entity (card, row, tile) or a line, or nothing — and the open
   *  container whose body it is in, when it is on no card. */
  point(entity: string | null, line: string | null = null, within: string | null = null) {
    if (entity === this.entity && line === this.line && within === this.within) return
    this.entity = entity
    this.line = line
    this.within = within
    this.update()
  }

  /** What holds what, as loaded: an entity's container. */
  setParents(parentOf: (id: string) => string | undefined) {
    if (parentOf === this.parentOf) return
    this.parentOf = parentOf
    this.pathStale = true
    this.update()
  }

  /** A step of the board's chrome is under the pointer (null: none) — where the reader is, while
   *  it is. */
  show(id: string | null) {
    if (id === this.shown) return
    this.shown = id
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
    this.place()
    for (const l of this.listeners) l()
  }

  /** Where the reader is, and the containers above it. */
  private place() {
    const pointed = this.hoverLights ? this.entity ?? this.within : null
    const here = this.shown ?? pointed ?? this.selection.at(-1) ?? null
    if (here === this.here && !this.pathStale) return
    this.here = here
    this.pathStale = false
    const path: string[] = []
    if (here) {
      const seen = new Set([here])
      for (let p = this.parentOf(here); p != null && !seen.has(p) && path.length < PATH_MAX; p = this.parentOf(p)) {
        seen.add(p)
        path.push(p)
      }
      path.reverse().push(here)
    }
    if (path.length === this.path.length && path.every((id, i) => id === this.path[i])) return
    this.path = path.length > 0 ? path : NO_PATH
    this.pathLights = new Map(path.map((id, i) => [id, i === path.length - 1 ? 'here' : 'path']))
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

/** Whether this entity is where the reader is, or above it. */
export function usePathLight(id: string): PathLight {
  const focus = useFocus()
  return useSyncExternalStore(focus.subscribe, () => focus.pathLight(id), () => '')
}

/** The containers above where the reader is, outermost first, then it (empty: nowhere). */
export function useLitPath(): readonly string[] {
  const focus = useFocus()
  return useSyncExternalStore(focus.subscribe, focus.litPath, () => NO_PATH)
}

/** Flow: whether where the reader is holds this card (it is on the card's path). */
export function useInsideHere(path: readonly string[] | undefined): boolean {
  const focus = useFocus()
  return useSyncExternalStore(focus.subscribe, () => {
    const here = focus.hereId()
    return here != null && path != null && path.includes(here)
  }, () => false)
}
