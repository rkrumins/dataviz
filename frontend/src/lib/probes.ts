/**
 * Measuring points the scale harness reads (`window.__gxProbe`), on in development and in the
 * harness's production build (`VITE_GX_PROBES=1`, `frontend/vite.harness.config.ts`) — and nothing
 * at all in the app's own build: every call returns before doing any work.
 *
 *  - `probe.time(name, fn)`: runs `fn`, adding its duration to `name` (count, total, max);
 *  - `probe.count(name, n)`: adds to a counter (index rebuilds, rows primed, requests…);
 *  - `probe.set(name, value)`: the latest value of something (the board's settled flag, its layout…).
 *
 * Reset between steps with `window.__gxProbe.reset()`; read with `window.__gxProbe.read()`.
 */
export const PROBES: boolean = import.meta.env.DEV || import.meta.env.VITE_GX_PROBES === '1'

interface Timing { n: number; total: number; max: number }
interface ProbeState {
  timings: Record<string, Timing>
  counts: Record<string, number>
  values: Record<string, unknown>
}

const state: ProbeState = { timings: {}, counts: {}, values: {} }

if (PROBES && typeof window !== 'undefined') {
  ;(window as unknown as { __gxProbe: unknown }).__gxProbe = {
    read: (): ProbeState => JSON.parse(JSON.stringify({ timings: state.timings, counts: state.counts })) as ProbeState,
    reset: () => { state.timings = {}; state.counts = {} },
    get: (name: string) => state.values[name],
  }
}

export const probe = {
  time<T>(name: string, fn: () => T): T {
    if (!PROBES) return fn()
    const started = performance.now()
    try {
      return fn()
    } finally {
      const ms = performance.now() - started
      const t = state.timings[name] ?? (state.timings[name] = { n: 0, total: 0, max: 0 })
      t.n += 1
      t.total += ms
      if (ms > t.max) t.max = ms
    }
  },
  count(name: string, n = 1): void {
    if (!PROBES) return
    state.counts[name] = (state.counts[name] ?? 0) + n
  },
  set(name: string, value: unknown): void {
    if (!PROBES) return
    state.values[name] = value
  },
}
