/**
 * changeListRetry — a change list the server is still preparing (503 busy, 504 past the request's
 * time, or the connection dropped) is asked for again for minutes, with a growing wait: for three
 * minutes from the fetch's first try, however long each try took; any other failure once, as every
 * query is.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { CHANGE_LIST_RETRY_BUDGET_MS, changeListRetry, changeListRetryDelay, changeListTry } from '../useVersioning'

const withStatus = (status: number) => Object.assign(new Error('x'), { status })

describe('changeListRetry', () => {
  it('keeps asking while the server prepares the list', () => {
    for (const e of [withStatus(503), withStatus(504), new TypeError('Failed to fetch')]) {
      expect(changeListRetry(0, e)).toBe(true)
      expect(changeListRetry(23, e)).toBe(true)
      expect(changeListRetry(24, e)).toBe(false)
    }
  })

  it('asks once more for anything else', () => {
    for (const e of [withStatus(404), withStatus(409), new Error('boom')]) {
      expect(changeListRetry(0, e)).toBe(true)
      expect(changeListRetry(1, e)).toBe(false)
    }
  })

  it('waits longer each time, never more than eight seconds', () => {
    expect([0, 1, 2, 3, 10].map(changeListRetryDelay)).toEqual([1000, 2000, 4000, 8000, 8000])
  })
})

describe('changeListTry — a budget from the fetch’s first try', () => {
  afterEach(() => { vi.useRealTimers() })

  const fail = (status: number) => () => Promise.reject(withStatus(status))
  const caught = (p: Promise<unknown>) => p.then(() => { throw new Error('resolved') }, (e: unknown) => e)

  it('stops asking three minutes after the first try, however few tries that was', async () => {
    vi.useFakeTimers()
    const signal = new AbortController().signal
    const first = await caught(changeListTry(signal, fail(503)))
    expect(changeListRetry(0, first)).toBe(true)
    // Each try waited 20 s for the server: the budget runs out long before the 24th.
    vi.advanceTimersByTime(CHANGE_LIST_RETRY_BUDGET_MS - 1)
    expect(changeListRetry(5, await caught(changeListTry(signal, fail(503))))).toBe(true)
    vi.advanceTimersByTime(1)
    expect(changeListRetry(6, await caught(changeListTry(signal, fail(503))))).toBe(false)
  })

  it('gives a new fetch — Try again — a budget of its own', async () => {
    vi.useFakeTimers()
    await caught(changeListTry(new AbortController().signal, fail(503)))
    vi.advanceTimersByTime(CHANGE_LIST_RETRY_BUDGET_MS)
    expect(changeListRetry(0, await caught(changeListTry(new AbortController().signal, fail(503))))).toBe(true)
  })

  it('answers what it was asked, and a failure that is no wait only once more', async () => {
    const signal = new AbortController().signal
    await expect(changeListTry(signal, () => Promise.resolve(7))).resolves.toBe(7)
    const gone = await caught(changeListTry(signal, fail(404)))
    expect(changeListRetry(0, gone)).toBe(true)
    expect(changeListRetry(1, gone)).toBe(false)
  })
})
