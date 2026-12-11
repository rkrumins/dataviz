/**
 * Report an error a part of the app caught, so admins can see what breaks and how often.
 *
 * One `client.error` telemetry row: where it broke (`surface`), the view, the error's name, its
 * message with what could name a person or an entity taken out, and the names of the components
 * it broke in — names only, never their props. Best-effort, as all telemetry is: a send that
 * fails is dropped. At most {@link REPORTS_PER_SURFACE} reports a page load for each surface, so
 * an error that repeats sends a few rows, not thousands.
 */
import type { ErrorInfo } from 'react'
import { recordEvent } from '@/services/telemetryService'

/** Reports a page load may send for one surface. */
export const REPORTS_PER_SURFACE = 3

const MESSAGE_MAX = 200
const NAME_MAX = 60
const COMPONENTS_MAX = 12

const sentBySurface = new Map<string, number>()

/**
 * The message without what could name a person or an entity: URNs, email addresses, ids
 * (UUIDs, long hex runs, prefixed ids such as `evt_3fa2…`) and long numbers. Cut to 200
 * characters.
 */
export function scrubMessage(message: string): string {
  return message
    .replace(/urn:[^\s'"`<>]+/gi, (urn) => `<urn>${urn.slice(urnLength(urn))}`)
    .replace(/[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g, '<email>')
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, '<id>')
    .replace(/\b[a-z]{1,8}_(?=[a-z0-9]*\d)[a-z0-9]{8,}\b/gi, '<id>')
    .replace(/\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{12,}\b/gi, '<id>')
    .replace(/\d{6,}/g, '<number>')
    .slice(0, MESSAGE_MAX)
}

/**
 * How much of a run that starts with `urn:` is the URN: it may hold brackets
 * (`urn:li:dataset:(…,PROD)`), but not a bracket it didn't open, nor the punctuation that ends a
 * sentence after it.
 */
function urnLength(run: string): number {
  let depth = 0
  let end = run.length
  for (let i = 0; i < run.length; i++) {
    const c = run[i]
    if (c === '(' || c === '[') depth++
    else if (c === ')' || c === ']') {
      if (depth === 0) { end = i; break }
      depth--
    }
  }
  while (end > 0 && '.,;:!?'.includes(run[end - 1])) end--
  return end
}

/**
 * The components an error broke in, nearest first: the capitalised names in React's component
 * stack (V8's "at Name (…)" and Firefox's and Safari's "Name@…"), each once, at most 12.
 */
export function componentNames(componentStack: string | null | undefined): string[] {
  const names: string[] = []
  for (const line of (componentStack ?? '').split('\n')) {
    const name = /^\s*at ([A-Za-z_$][\w$.]*)/.exec(line)?.[1] ?? /^\s*([A-Za-z_$][\w$.]*)@/.exec(line)?.[1]
    if (!name || !/^[A-Z]/.test(name)) continue
    const short = name.slice(0, NAME_MAX)
    if (!names.includes(short)) names.push(short)
    if (names.length >= COMPONENTS_MAX) break
  }
  return names
}

/**
 * Send one report for an error `surface` caught. Returns whether it was sent: false past the
 * page load's allowance for that surface.
 */
export function reportClientError(
  surface: string,
  error: unknown,
  info?: Pick<ErrorInfo, 'componentStack'> | null,
  context: { viewId?: string | null } = {},
): boolean {
  const sent = sentBySurface.get(surface) ?? 0
  if (sent >= REPORTS_PER_SURFACE) return false
  sentBySurface.set(surface, sent + 1)
  const err = error instanceof Error ? error : new Error(String(error))
  recordEvent('client.error', {
    surface,
    viewId: context.viewId ?? null,
    name: (err.name || 'Error').slice(0, NAME_MAX),
    message: scrubMessage(err.message ?? ''),
    components: componentNames(info?.componentStack),
  })
  return true
}

/** Forget what this page load has sent, so each test starts with a full allowance. */
export function resetClientErrorReportsForTests(): void {
  sentBySurface.clear()
}
