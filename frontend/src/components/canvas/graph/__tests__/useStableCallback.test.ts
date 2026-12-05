/**
 * One function for a component's life, calling the latest one it was given: a handler the panel
 * keeps never holds the render it was made in.
 */
import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useStableCallback, useStableHandlers } from '../useStableCallback'

describe('useStableCallback', () => {
  it('keeps its identity across renders and calls the latest function', () => {
    const { result, rerender } = renderHook(({ n }) => useStableCallback((x: number) => x + n), { initialProps: { n: 1 } })
    const first = result.current
    expect(first(10)).toBe(11)
    rerender({ n: 5 })
    expect(result.current).toBe(first)
    expect(first(10)).toBe(15)
  })

  it('is never the function it was given', () => {
    const given = (x: number) => x
    const { result } = renderHook(() => useStableCallback(given))
    expect(result.current).not.toBe(given)
    expect(result.current(3)).toBe(3)
  })
})

describe('useStableHandlers', () => {
  it('keeps one object, whose handlers keep their identity and call the latest ones', () => {
    const { result, rerender } = renderHook(({ n }) => useStableHandlers({
      add: (x: number) => x + n,
      name: () => `n=${n}`,
    }), { initialProps: { n: 1 } })
    const first = result.current
    const { add, name } = first
    expect(add(10)).toBe(11)
    expect(name()).toBe('n=1')
    rerender({ n: 5 })
    expect(result.current).toBe(first)
    expect(result.current.add).toBe(add)
    expect(add(10)).toBe(15)
    expect(name()).toBe('n=5')
  })
})
