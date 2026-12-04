import { useCallback, useInsertionEffect, useRef, type RefObject } from 'react'

/** The latest `fn`, taken up as each render commits (before any layout effect runs). */
function useLatest<F>(fn: F): RefObject<F> {
  const ref = useRef(fn)
  useInsertionEffect(() => { ref.current = fn })
  return ref
}

/**
 * One function for the component's life, which calls the latest `fn` — for handlers, never for
 * work done while rendering.
 *
 * Unlike `useCallback(fn, deps)`, it holds no render. In V8 every closure a render makes shares
 * that render's scope, so a callback memoised across renders keeps its render's values alive —
 * and the callbacks memoised in that render, and theirs, back to the first.
 */
export function useStableCallback<F extends (...args: never[]) => unknown>(fn: F): F {
  // `fn` is handed on, never captured here: the function made below holds the ref alone.
  const latest = useLatest(fn)
  const call = useCallback((...args: Parameters<F>) => latest.current(...args), [latest])
  return call as unknown as F
}
