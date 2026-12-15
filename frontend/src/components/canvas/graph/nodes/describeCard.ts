/**
 * What a screen reader says of a card beyond its name: what it is and how it stands, in one
 * sentence — the words a sighted reader takes from its type line, its pill, its marks and its
 * ports. Pure; CardA11y renders it into the hidden span the card's node is described by.
 */
import type { ChangeMark } from './useChangeMark'

export type TraceRole = 'focus' | 'up' | 'down' | 'both' | 'host'

export interface CardState {
  /** Its type, as the board names it ("Domain"). */
  type: string
  /** It can hold others. */
  container: boolean
  open: boolean
  /** How many it holds (null: not known), and what they are called, already in number. */
  count: number | null
  noun: string
  /** Opening it failed, or it holds nothing. */
  failed?: boolean
  empty?: boolean
  selected?: boolean
  /** It matches the search; matches inside it. */
  match?: boolean
  matchesInside?: number
  /** Its part in a trace on the board. */
  trace?: TraceRole
  /** What this draft did to it, and whether something inside it changed. */
  change?: ChangeMark
  changedInside?: boolean
  /** How many changes saved on the draft it holds, at any depth (the server's count). */
  savedInside?: number
  /** The flows the board draws into and out of it. */
  flows?: { in: number; out: number }
}

const TRACE: Record<TraceRole, string> = {
  focus: 'the trace’s focus',
  up: 'upstream in the trace',
  down: 'downstream in the trace',
  both: 'upstream and downstream in the trace',
  host: 'holds part of the trace',
}

const CHANGE: Record<ChangeMark, string> = {
  'added:staged': 'new in this draft, not saved yet',
  'added:committed': 'new in this draft',
  'modified:staged': 'edited in this draft, not saved yet',
  'modified:committed': 'edited in this draft',
  'removed:staged': 'deleted in this draft, not saved yet',
  'removed:committed': 'deleted in this draft',
}

const flows = (n: number) => `${n.toLocaleString()} ${n === 1 ? 'flow' : 'flows'}`

export function describeCard(s: CardState): string {
  const parts: string[] = [s.type]
  if (s.container) {
    parts.push(s.open ? 'open' : 'closed')
    if (s.failed) parts.push('couldn’t load what’s inside')
    else if (s.empty || s.count === 0) parts.push('nothing inside')
    else if (s.count != null) parts.push(`${s.count.toLocaleString()} ${s.noun}`)
  }
  if (s.selected) parts.push('selected')
  if (s.match) parts.push('matches the search')
  if (s.matchesInside) parts.push(`${s.matchesInside.toLocaleString()} ${s.matchesInside === 1 ? 'match' : 'matches'} inside`)
  if (s.trace) parts.push(TRACE[s.trace])
  if (s.change) parts.push(CHANGE[s.change])
  else if (s.changedInside) parts.push('changed inside')
  if (s.savedInside) parts.push(`${s.savedInside.toLocaleString()} saved ${s.savedInside === 1 ? 'change' : 'changes'} inside`)
  if (s.flows && (s.flows.in > 0 || s.flows.out > 0)) {
    parts.push(s.flows.in > 0 && s.flows.out > 0
      ? `${flows(s.flows.in)} in, ${s.flows.out.toLocaleString()} out`
      : s.flows.in > 0 ? `${flows(s.flows.in)} in` : `${flows(s.flows.out)} out`)
  }
  return parts.join(', ')
}

/** What a screen reader says of a table's column, as its option's name: what it is called, its data
 *  type, whether it holds personal data, and how it stands (whether it is selected, the option says
 *  itself) — the words a sighted reader takes from its row. */
export function describeRow(s: {
  name: string
  /** The identifier the row shows under or beside its name (the Technical view, IDs on). */
  id?: string
  dataType?: string | null
  personal?: boolean
  match?: boolean
  trace?: TraceRole
  change?: ChangeMark
}): string {
  const parts = [s.name]
  if (s.id) parts.push(s.id)
  if (s.dataType) parts.push(s.dataType)
  if (s.personal) parts.push('personal data')
  if (s.match) parts.push('matches the search')
  if (s.trace) parts.push(TRACE[s.trace])
  if (s.change) parts.push(CHANGE[s.change])
  return parts.join(', ')
}
