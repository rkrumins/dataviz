import { useCallback, useInsertionEffect, useRef, useState, type RefObject } from 'react'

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

type Handlers<T> = { [K in keyof T]: (...args: never[]) => unknown }

/**
 * One object of handlers for the component's life, each calling the latest one under its key —
 * `useStableCallback` for an object handed on whole (a context's value). Its keys are the first
 * render's, and each must always be a function.
 */
export function useStableHandlers<T extends Handlers<T>>(handlers: T): T {
  const latest = useLatest(handlers)
  // The keys, not the handlers: what the functions below are made in holds the ref and the names.
  const keys = Object.keys(handlers) as (keyof T)[]
  const [stable] = useState(() => {
    const out = {} as Record<keyof T, (...args: unknown[]) => unknown>
    for (const key of keys) out[key] = (...args) => (latest.current[key] as unknown as (...a: unknown[]) => unknown)(...args)
    return out as unknown as T
  })
  return stable
}
