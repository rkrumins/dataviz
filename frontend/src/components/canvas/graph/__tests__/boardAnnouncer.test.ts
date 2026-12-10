/**
 * The board's status region (R8.2): what it is told to say is read once its region has been
 * emptied and written again — so the same words said twice are read twice — and of several said
 * at once, only the last.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { BoardAnnouncer, SAY_AFTER_MS } from '../state/boardAnnouncer'

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe('BoardAnnouncer', () => {
  it('empties its region, then writes the words a moment later: the same words are read again', () => {
    const region = document.createElement('div')
    const announcer = new BoardAnnouncer()
    announcer.attach(region)
    announcer.say('Finance opened, 8 inside')
    expect(region.textContent).toBe('')
    vi.advanceTimersByTime(SAY_AFTER_MS)
    expect(region.textContent).toBe('Finance opened, 8 inside')
    announcer.say('Finance opened, 8 inside')
    expect(region.textContent).toBe('')
    vi.advanceTimersByTime(SAY_AFTER_MS)
    expect(region.textContent).toBe('Finance opened, 8 inside')
  })

  it('says only the last of several said at once, and nothing once its region is gone', () => {
    const region = document.createElement('div')
    const announcer = new BoardAnnouncer()
    announcer.say('before any region')
    announcer.attach(region)
    announcer.say('one')
    announcer.say('two')
    vi.advanceTimersByTime(SAY_AFTER_MS)
    expect(region.textContent).toBe('two')
    announcer.say('three')
    announcer.attach(null)
    vi.advanceTimersByTime(SAY_AFTER_MS)
    expect(region.textContent).toBe('')
  })
})
