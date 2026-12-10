/**
 * A caught error becomes one `client.error` telemetry row: where, what, and in which components —
 * with what could name a person or an entity taken out of its message, and a few a page load
 * at most for each part of the app.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { recordEvent } = vi.hoisted(() => ({ recordEvent: vi.fn() }))
vi.mock('@/services/telemetryService', () => ({ recordEvent }))

import {
  REPORTS_PER_SURFACE,
  componentNames,
  reportClientError,
  resetClientErrorReportsForTests,
  scrubMessage,
} from './reportClientError'

beforeEach(() => {
  recordEvent.mockClear()
  resetClientErrorReportsForTests()
})

describe('scrubMessage', () => {
  it.each([
    ['Cannot open urn:li:dataset:(prod,orders.raw,PROD) here', 'Cannot open <urn> here'],
    ['No node urn:col:orders.id', 'No node <urn>'],
    ['No node urn:col:orders.id.', 'No node <urn>.'],
    ['Lost (see urn:x:y) twice', 'Lost (see <urn>) twice'],
    ['Owner jane.doe+data@example.co.uk has no access', 'Owner <email> has no access'],
    ['View 3fa85f64-5717-4562-b3fc-2c963f66afa6 is gone', 'View <id> is gone'],
    ['Event evt_3fa85f645717 missing', 'Event <id> missing'],
    ['Hash 9b705795f8ab3c2d1e0f mismatch', 'Hash <id> mismatch'],
    ['Row 12345678 of 99', 'Row <number> of 99'],
  ])('takes out what could name someone or something: %s', (raw, scrubbed) => {
    expect(scrubMessage(raw)).toBe(scrubbed)
  })

  it('keeps what says what went wrong', () => {
    const message = "Cannot read properties of undefined (reading 'x') in useGraphHydration at node_modules/react"
    expect(scrubMessage(message)).toBe(message)
    // A short id is no one's: usr_dan, ws_a.
    expect(scrubMessage('usr_dan in ws_a')).toBe('usr_dan in ws_a')
  })

  it('is cut to 200 characters', () => {
    expect(scrubMessage('x'.repeat(500))).toHaveLength(200)
  })
})

describe('componentNames', () => {
  it("reads React's component stack, nearest first, components only, each once", () => {
    const stack = [
      '',
      '    at EntityNode (http://localhost:5173/src/components/canvas/graph/nodes/EntityNode.tsx:12:3)',
      '    at div',
      '    at NodeWrapper (http://localhost:5173/node_modules/.vite/deps/@xyflow_react.js:1:2)',
      '    at EntityNode (http://localhost:5173/src/components/canvas/graph/nodes/EntityNode.tsx:12:3)',
      '    at Suspense',
      '    at GraphBoard (http://localhost:5173/src/components/canvas/graph/GraphBoard.tsx:40:1)',
    ].join('\n')
    expect(componentNames(stack)).toEqual(['EntityNode', 'NodeWrapper', 'Suspense', 'GraphBoard'])
  })

  it("reads Firefox's and Safari's form too", () => {
    expect(componentNames('\nEntityNode@http://localhost/a.js:1:2\ndiv@unknown:0:0\nGraphBoard@http://localhost/b.js:3:4'))
      .toEqual(['EntityNode', 'GraphBoard'])
  })

  it('keeps at most 12', () => {
    const stack = Array.from({ length: 30 }, (_, i) => `    at Part${i} (x.js:1:1)`).join('\n')
    expect(componentNames(stack)).toHaveLength(12)
    expect(componentNames(null)).toEqual([])
  })
})

describe('reportClientError', () => {
  it('sends where, what and in which components', () => {
    const error = new TypeError('No node urn:col:orders.id')
    expect(reportClientError('graph-board', error, { componentStack: '\n    at EntityNode (a.js:1:1)' }, { viewId: 'view_a' }))
      .toBe(true)
    expect(recordEvent).toHaveBeenCalledWith('client.error', {
      surface: 'graph-board',
      viewId: 'view_a',
      name: 'TypeError',
      message: 'No node <urn>',
      components: ['EntityNode'],
    })
  })

  it('takes anything thrown, not only errors', () => {
    reportClientError('graph-board', 'it broke')
    expect(recordEvent).toHaveBeenCalledWith('client.error', expect.objectContaining({
      name: 'Error', message: 'it broke', viewId: null, components: [],
    }))
  })

  it('sends a few a page load for each part of the app, no more', () => {
    for (let i = 0; i < 10; i++) reportClientError('graph-board', new Error(`boom ${i}`))
    expect(recordEvent).toHaveBeenCalledTimes(REPORTS_PER_SURFACE)
    expect(reportClientError('graph-board', new Error('again'))).toBe(false)
    // Another part of the app has its own allowance.
    expect(reportClientError('elsewhere', new Error('boom'))).toBe(true)
    expect(recordEvent).toHaveBeenCalledTimes(REPORTS_PER_SURFACE + 1)
  })

  it("stays inside the server's payload cap", () => {
    const stack = Array.from({ length: 30 }, (_, i) => `    at ${'Long'.repeat(30)}${i} (x.js:1:1)`).join('\n')
    reportClientError('graph-board', new Error('y'.repeat(5_000)), { componentStack: stack }, { viewId: 'v'.repeat(64) })
    const payload = recordEvent.mock.calls[0][1] as Record<string, unknown>
    // The server measures Python's str() of the payload; JSON is at least as long.
    expect(JSON.stringify(payload).length).toBeLessThan(2_000)
  })
})
