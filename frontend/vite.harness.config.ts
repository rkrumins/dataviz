/**
 * The Graph harness as a production build — minified, React's production build — so the scale
 * fixtures (`scripts/graph-scale.mjs`) measure what people run, not the development build. The
 * board's measuring points stay on (`VITE_GX_PROBES=1`, `src/lib/probes.ts`); everything else is
 * the app's own build config.
 *
 *   npm run harness:graph:build   → dist-harness/
 *   npm run harness:graph:prod    → build, then serve it on :5299
 */
import { mergeConfig } from 'vite'
import base from './vite.config'

process.env.VITE_GX_PROBES = '1'

export default mergeConfig(base, {
  build: {
    outDir: 'dist-harness',
    emptyOutDir: true,
    sourcemap: true,
    rollupOptions: { input: { graph: 'graph-harness.html' } },
  },
  preview: { port: 5299, strictPort: true },
})
