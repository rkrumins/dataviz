/**
 * `showEndPaths` / `showEndPathsOnHover` — whether a relationship's ends say
 * where they sit, and whether the tip on a hovered line does too. A person's
 * preference, remembered across opens; a state stored before the keys
 * existed keeps the defaults without a migration.
 */
import { beforeEach, describe, expect, it } from 'vitest'
import { renderHook, act } from '@testing-library/react'

import { usePreferencesStore } from '../preferences'
import { useEndPathsShown } from '@/hooks/useEndPathsShown'

beforeEach(() => {
  usePreferencesStore.setState(usePreferencesStore.getInitialState(), true)
})

describe('preferences — where relationship ends sit', () => {
  it('both are on by default', () => {
    expect(usePreferencesStore.getState().showEndPaths).toBe(true)
    expect(usePreferencesStore.getState().showEndPathsOnHover).toBe(true)
  })

  it('a toggle is stored', () => {
    usePreferencesStore.getState().toggleEndPaths()
    usePreferencesStore.getState().toggleEndPathsOnHover()
    const stored = JSON.parse(localStorage.getItem('nexus-preferences') ?? '{}')
    expect(stored.state.showEndPaths).toBe(false)
    expect(stored.state.showEndPathsOnHover).toBe(false)
  })

  it('a state stored before the keys existed keeps the defaults', async () => {
    localStorage.setItem('nexus-preferences', JSON.stringify({ state: { canvasDensity: 'compact' }, version: 10 }))
    await usePreferencesStore.persist.rehydrate()
    expect(usePreferencesStore.getState().canvasDensity).toBe('compact')
    expect(usePreferencesStore.getState().showEndPaths).toBe(true)
    expect(usePreferencesStore.getState().showEndPathsOnHover).toBe(true)
  })

  it('the hover tip needs both switches; lists need only the first', () => {
    const lists = renderHook(() => useEndPathsShown('lists'))
    const hover = renderHook(() => useEndPathsShown('hover'))
    expect([lists.result.current, hover.result.current]).toEqual([true, true])

    act(() => usePreferencesStore.getState().toggleEndPathsOnHover())
    expect([lists.result.current, hover.result.current]).toEqual([true, false])

    act(() => {
      usePreferencesStore.getState().toggleEndPathsOnHover()
      usePreferencesStore.getState().toggleEndPaths()
    })
    expect([lists.result.current, hover.result.current]).toEqual([false, false])
  })

  it('Reset on the canvas settings leaves them as they are', () => {
    usePreferencesStore.getState().toggleEndPaths()
    usePreferencesStore.getState().resetCanvasDisplaySettings()
    expect(usePreferencesStore.getState().showEndPaths).toBe(false)
  })
})
